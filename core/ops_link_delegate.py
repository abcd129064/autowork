# -*- coding: utf-8 -*-
"""表格「操作列」文字链接委托：单元格内自绘多段可点击文本。两个必须遵守的点。"""

from PySide6.QtCore import Qt, QEvent, QRect
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QStyleOptionViewItem

from qfluentwidgets import isDarkTheme, qconfig
from qfluentwidgets.components.widgets.table_view import TableItemDelegate

from core.design_tokens import SEMANTIC
from core.theme_qss import current_accent_hex

try:  # 轻量委托
    from core.lean_table_delegate import LeanTableDelegate
except Exception:  # pragma: no cover - 仅在 PySide6/qfluentwidgets 缺失时
    LeanTableDelegate = TableItemDelegate

# 操作列链接数据角色
LINKS_ROLE = int(Qt.ItemDataRole.UserRole) + 2

# 文本内边距与 LeanTableDelegate 一致，保证操作列与其余列左边线对齐
_INSET_L = 15
_INSET_R = 9
_GAP = 14           # 链接间距
_HIT_PAD = 5        # 命中矩形左右放宽
_FONT_SCALE = 0.92  # 链接字号 = 表格字号 × 0.92

# 色键 → 颜色⚠️ 顺序 = (深色主题用, 浅色主题用)。 修复：曾按 [1 if dark else 0]反取——深色画 #333 深底隐身、浅色画 #c8d0dc 白底看不清
_GHOST_FG = ("#c8d0dc", "#333333")


def _link_color(key: str, dark: bool) -> QColor:
    """色键 → 实际颜色：primary 跟随当前强调色，danger 固定，余下按 ghost 灰取。ghost 灰在深浅主题下取值相反，取错方向会让文字与底色同色而「隐身」。"""
    if key == "primary":
        return QColor(current_accent_hex())
    if key == "danger":
        return QColor(SEMANTIC["danger"])
    return QColor(_GHOST_FG[0 if dark else 1])


class _OpsLinkMixin:
    """为表格委托追加「单元格内文字链接」的绘制与命中。mixin 必须写在基类之前，否则基类的 paint/editorEvent 会覆盖链接绘制与命中断言，操作列直接画不出来。"""

    # 类级默认值：即便未走 init_ops_links 也不会 AttributeError
    _ops_handler = None
    _ops_hooked = False
    _ops_watch = None       # 已装事件过滤器的视口
    _hover_link = None      # (row, col, 链接序)
    _hover_rect = None      # 上一次高亮所在矩形，用于精准局部重绘
    _pressed_link = None    # 左键按下时命中的链接
    _link_font_key = None
    _link_font = None
    _link_fm = None
    _color_cache = None
    _pen_cache = None
    _dark_cache = None
    _geom_cache = None

    # 装配

    def init_ops_links(self, handler=None):
        """绑定点击回调 ``handler(row, col, action_key)``，挂主题失效与悬停过滤。两个信号都要接：``themeChanged`` 只跟深/浅模式，强调色更换走 ``themeColorChanged``。"""
        # 构造时把运行字段存到 self 上，整个对象生命周期都能用
        self._ops_handler = handler
        self._watch_viewport(True)
        if not self._ops_hooked:
            self._ops_hooked = True
            for sig in (getattr(qconfig, "themeChanged", None),
                        getattr(qconfig, "themeColorChanged", None)):
                try:
                    if sig is not None:
                        sig.connect(self._ops_invalidate)
                except Exception:
                    pass

    def _ops_invalidate(self, *_args):
        """主题切换：颜色缓存作废并整表重绘。"""
        # 颜色对象缓存在委托实例上，主题或强调色一变必须整体作废；只重绘不失效缓存会让链接继续用旧色，切主题后整列颜色不对
        self._color_cache = None
        self._pen_cache = None
        self._dark_cache = None
        self._geom_cache = None
        vp = self._viewport()
        if vp is not None:
            vp.update()

    def _viewport(self):
        view = self.parent()
        try:
            return view.viewport() if view is not None else None
        except Exception:
            return None

    # 字体与字测

    def _font_for(self, option):
        """取链接专用字体与字测，只在基础字体三元组变化时重建。QFontMetrics 构造不便宜，绘制与命中又都要用；不缓存等于滚动时每格重建。"""
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        base = option.font
        key = (base.family(), base.pointSizeF(), base.bold())
        if self._link_font_key != key:
            # 构造时把运行字段和运行字段存到 self 上，整个对象生命周期都能用
            f = QFont(base)
            f.setPointSizeF(base.pointSizeF() * _FONT_SCALE)
            self._link_font_key = key
            self._link_font = f
            self._link_fm = QFontMetrics(f)
        return self._link_font, self._link_fm

    def _color(self, key, dark):
        """按 (色键, 主题) 缓存 QColor，避免 60 行 × 3 段逐格构造。"""
        if self._color_cache is None:
            self._color_cache = {}
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        ck = (key, dark)
        c = self._color_cache.get(ck)
        if c is None:
            # 连续完成中间变量计算以及实例字段赋值，每一步都在为下一句做铺垫
            c = _link_color(key, dark)
            self._color_cache[ck] = c
        return c

    # 几何：绘制与命中共用唯一算式

    def _link_geom(self, option, links):
        """单元格矩形 → [(文案, 色键, 动作键, 绘制矩形)]。"""
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        font, fm = self._font_for(option)
        rect = option.rect
        key = (rect.x(), rect.y(), rect.width(), rect.height(),
               self._link_font_key, tuple(tuple(l) for l in links))
        if self._geom_cache is None:
            self._geom_cache = {}
        hit = self._geom_cache.get(key)
        if hit is not None:
            return hit

        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        right = rect.right() - _INSET_R
        x = rect.left() + _INSET_L
        texts = [str(link[0]) for link in links]
        widths = [fm.horizontalAdvance(t) for t in texts]
        n = len(links)
        gap = _GAP
        avail = right - x
        if sum(widths) + gap * (n - 1) > avail:
            gap = max(4, int((avail - sum(widths)) / max(1, n - 1)))
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        y = rect.center().y() - fm.height() // 2
        out = []
        for i, link in enumerate(links):
            # 这段连续算出几个关键变量备用，后面几步直接引用结果
            w = widths[i]
            text = texts[i]
            if x + w > right:  # 末段放不下：截断并收尾
                # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
                w = max(0, right - x)
                text = fm.elidedText(text, Qt.TextElideMode.ElideRight, w)
                out.append((text, link[1], link[2] if len(link) > 2 else "",
                            QRect(x, y, w, fm.height())))
                break
            # 把业务方法调用和数值累计放在一起做，处理完的结果直接给后面用
            out.append((text, link[1], link[2] if len(link) > 2 else "",
                        QRect(x, y, w, fm.height())))
            x += w + gap
        res = tuple(out)
        if len(self._geom_cache) > 512:
            self._geom_cache.clear()
        self._geom_cache[key] = res
        return res

    def _pen_for(self, key, dark):
        """预构造链接 QPen。"""
        if self._pen_cache is None:
            self._pen_cache = {}
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        ck = (key, dark)
        pen = self._pen_cache.get(ck)
        if pen is None:
            # 连续完成中间变量计算以及实例字段赋值，每一步都在为下一句做铺垫
            pen = QPen(self._color(key, dark))
            self._pen_cache[ck] = pen
        return pen

    def _is_dark(self):
        if self._dark_cache is None:
            self._dark_cache = bool(isDarkTheme())
        return self._dark_cache

    @staticmethod
    def _links_of(index):
        """取单元格链接清单；非链接格与空清单一律返回 None，调用方只判一次。"""
        links = index.data(LINKS_ROLE)
        if isinstance(links, (list, tuple)) and links:
            return links
        return None

    # 绘制

    def paint(self, painter, option, index):
        # 基类负责背景/整行 hover/选中指示条/勾选框/普通文本
        super().paint(painter, option, index)
        links = self._links_of(index)
        if links is None:
            return
        # 主题态缓存在委托实例上，themeChanged/themeColorChanged 经 _ops_invalidate 失效
        dark = self._is_dark()
        hover = self._hover_link
        hovered = (hover[2] if hover is not None
                   and (hover[0], hover[1]) == (index.row(), index.column())
                   else -1)
        font, _fm = self._font_for(option)
        geom = self._link_geom(option, links)
        painter.save()
        painter.setClipRect(option.rect)
        # 关抗锯齿是为了与基类文本的像素栅格对齐；开了链接字会比整表其余文字发虚
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.setFont(font)
        for i, (text, ckey, _act, r) in enumerate(geom):
            # 这一段按顺序调用相关方法，把数据一步步处理到位
            painter.setPen(self._pen_for(ckey, dark))
            painter.drawText(
                r, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                text)
            if i == hovered:  # 悬停段加下划线，替代原按钮的底色反馈
                painter.drawLine(r.left(), r.bottom(), r.right(), r.bottom())
        painter.restore()

    # 命中与事件

    def _hit(self, option, links, pos):
        """鼠标点 → 链接序；纵向放开到整格高，比按钮更好点。"""
        # 纵向放开到整格高、横向外扩 pad：纯文字比按钮难点中，命中区要补偿
        pad = min(_HIT_PAD, max(2, _GAP // 2))
        rect = option.rect
        for i, (_t, _c, _a, r) in enumerate(self._link_geom(option, links)):
            hit = QRect(r.left() - pad, rect.top(),
                        r.width() + pad * 2, rect.height())
            if hit.contains(pos):
                return i
        return -1

    @staticmethod
    def _event_pos(event):
        """Qt6 用 position()、Qt5 只有 pos()；两种事件对象都要取得到坐标。"""
        try:
            return event.position().toPoint()
        except AttributeError:
            return event.pos()

    def _set_hover(self, want, rect=None):
        """切换悬停段：局部重绘旧/新矩形 + 手型光标，避免整视口刷新。"""
        if self._hover_link == want:
            return
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        old = self._hover_rect
        new = (QRect(rect).adjusted(-2, -2, 2, 2)
               if (rect is not None and want is not None) else None)
        self._hover_link = want
        self._hover_rect = new
        vp = self._viewport()
        if vp is None:
            return
        vp.setCursor(Qt.CursorShape.PointingHandCursor if want is not None
                     else Qt.CursorShape.ArrowCursor)
        if old is not None:
            vp.update(old)
        if new is not None:
            vp.update(new)

    def _apply_hover(self, index, option, pos):
        """按坐标更新悬停段，返回是否命中。"""
        links = self._links_of(index)
        if links is None:
            self._set_hover(None)
            return False
        # 先把中间变量计算准备好，再接着处理业务方法调用，几步连着做完
        i = self._hit(option, links, pos)
        self._set_hover(None if i < 0 else (index.row(), index.column(), i),
                        option.rect)
        return i >= 0

    # 悬停通道：直接过滤视口鼠标事件

    def _watch_viewport(self, on):
        """在视口上装/卸事件过滤器。挂视口而不是视图：视口才是鼠标真正落在的控件，挂在外层视图上收不到整块的 MouseMove/Leave。"""
        vp = self._viewport()
        if vp is None:
            return
        if on:
            if self._ops_watch is not vp:
                # 这组调用配合完成一段连贯处理，结果留给后面接着用
                self._unwatch_viewport()
                vp.installEventFilter(self)
                self._ops_watch = vp
        else:
            self._unwatch_viewport()

    def _unwatch_viewport(self):
        # 先把中间变量计算准备好，再接着处理实例字段赋值，几步连着做完
        vp = self._ops_watch
        self._ops_watch = None
        if vp is not None:
            try:
                vp.removeEventFilter(self)
            except Exception:
                pass

    def teardown_ops_links(self):
        """委托被新实例取代时调用：摘掉过滤器，避免残留实例继续响应事件。"""
        # 连续完成业务方法调用以及实例字段赋值，每一步都在为下一句做铺垫
        self._unwatch_viewport()
        self._ops_handler = None

    def eventFilter(self, obj, event):
        """无按键悬停反馈 + 吞掉落在链接上的双击。``editorEvent`` 是否收到 MouseMove 各 Qt 版本口径不一，不能当作悬停的唯一通道。"""
        if obj is not self._ops_watch:
            return super().eventFilter(obj, event)
        et = event.type()
        if et == QEvent.Type.MouseMove:
            spot = self._link_cell(obj, self._event_pos(event))
            if spot is None:
                self._set_hover(None)
            else:
                self._apply_hover(spot[0], spot[1], self._event_pos(event))
        elif et == QEvent.Type.Leave:
            self._set_hover(None)
        elif et == QEvent.Type.MouseButtonDblClick:
            # 这几行连续准备后续要用的数据，中间变量都在这里算好
            pos = self._event_pos(event)
            spot = self._link_cell(obj, pos)
            if spot is not None and self._hit(spot[1],
                                              self._links_of(spot[0]), pos) >= 0:
                event.accept()
                return True  # 视图看不到这次双击：不触发行编辑，也不重复动作
        return super().eventFilter(obj, event)

    def _link_cell(self, vp, pos):
        """视口坐标 → (index, option)；不在链接格上返回 None。自建 option 只填 rect 与字体，成本极低；字体取视口的。"""
        view = self.parent()
        if view is None:
            return None
        try:
            index = view.indexAt(pos)
        except Exception:
            return None
        if not index.isValid() or self._links_of(index) is None:
            return None
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        option = QStyleOptionViewItem()
        option.rect = view.visualRect(index)
        option.font = vp.font()
        return index, option

    def editorEvent(self, event, model, option, index):
        """链接格的点击与悬停：按下只记账，抬起时与按下同段才回调。按下时不 accept，整行选中与拖选滚动仍走视图默认路径；一旦在按下就吞掉事件，用户拖选多行时鼠标经过操作列就会被打断。"""
        links = self._links_of(index) if index.isValid() else None
        if links is None:
            # 先把业务方法调用准备好，再接着处理实例字段赋值，几步连着做完
            self._set_hover(None)
            self._pressed_link = None
            return super().editorEvent(event, model, option, index)
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        et = event.type()
        pos = self._event_pos(event)
        spot = (index.row(), index.column())
        if et == QEvent.Type.MouseButtonPress:
            if event.button() == Qt.MouseButton.LeftButton:
                i = self._hit(option, links, pos)
                # 只记账，事件照常放行
                self._pressed_link = (spot[0], spot[1], i) if i >= 0 else None
            else:
                self._pressed_link = None
        elif et == QEvent.Type.MouseButtonRelease:
            if event.button() == Qt.MouseButton.LeftButton:
                # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
                i = self._hit(option, links, pos)
                pressed = self._pressed_link
                self._pressed_link = None
                if i >= 0 and pressed == (spot[0], spot[1], i):
                    # 与 QPushButton 同语义：按下+抬起落在同一段才触发，避免跨行拖选、或在别处按下本格抬起时误发操作
                    cb = self._ops_handler
                    if cb is not None:
                        cb(spot[0], spot[1], links[i][2])
                    return True
        elif et == QEvent.Type.MouseButtonDblClick:
            if self._hit(option, links, pos) >= 0:
                # 兼容补集：正常情况下落在链接上的双击已在 eventFilter 被吞，这里只防过滤器未装上的极端场景
                return True
        elif et == QEvent.Type.MouseMove:
            # 补集：部分 Qt 版本会把无按键移动也转给委托，逻辑幂等
            self._apply_hover(index, option, pos)
        elif et == QEvent.Type.Leave:
            self._set_hover(None)
        return super().editorEvent(event, model, option, index)


class OpsLeanDelegate(_OpsLinkMixin, LeanTableDelegate):
    """轻量文本绘制 + 操作列文字链接。"""


class OpsPlainDelegate(_OpsLinkMixin, TableItemDelegate):
    """库委托绘制 + 操作列文字链接。不能与 Lean 版合并：两者基类不同，设置页开关切换时由 install_ops_links 选类重建。"""


# 「沿用现有回调」哨兵：区分「没传 handler」与「显式传 None 清空」，二者都用 None 表示的话，性能开关重建后会把绑定的点击回调悄悄抹掉
_KEEP = object()


def _lean_enabled() -> bool:
    """读轻量委托开关；读不到按「开启」处理。导入或读配置异常时退到 Lean 形态只是少一层文本加速、功能不受影响；反过来退成库委托，会在开关本该开启的场景白丢性能。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        from core.perf import is_lean_delegate_enabled
        return bool(is_lean_delegate_enabled())
    except Exception:
        return True


def _delegate_classes(table):
    """取该表的 (lean 形态, 库委托形态) 两个委托类，返回本模块基类作默认。"""
    pair = getattr(table, "_OPS_DELEGATE_CLASSES", None)
    if isinstance(pair, tuple) and len(pair) == 2:
        return pair
    return OpsLeanDelegate, OpsPlainDelegate


def install_ops_links(table, handler=_KEEP):
    """把表格当前委托换成带操作链接的同族委托，返回新委托。"""
    # 这段连续算出几个关键变量备用，后面几步直接引用结果
    lean = _lean_enabled()
    lean_cls, plain_cls = _delegate_classes(table)
    cls = lean_cls if lean else plain_cls
    # 表可能还没设过委托，用 getattr 兜底；qfluentwidgets 的 TableBase 一定有该属性
    cur = getattr(table, "delegate", None)
    if isinstance(cur, cls):
        if handler is not _KEEP:
            cur.init_ops_links(handler)
        return cur
    # 把中间变量计算和业务方法调用放在一起做，处理完的结果直接给后面用
    new = cls(table)
    new.init_ops_links(None if handler is _KEEP else handler)
    if handler is _KEEP and isinstance(cur, _OpsLinkMixin):
        new._ops_handler = cur._ops_handler
    # 迁移视图推给委托的行状态，避免切换瞬间高亮丢失
    if cur is not None:
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # 这几行连续准备后续要用的数据，中间变量都在这里算好
            new.hoverRow = cur.hoverRow
            new.pressedRow = cur.pressedRow
            new.selectedRows = set(cur.selectedRows)
            new.lightCheckedColor = cur.lightCheckedColor
            new.darkCheckedColor = cur.darkCheckedColor
        except Exception:
            pass
    table.setItemDelegate(new)
    if isinstance(cur, _OpsLinkMixin):
        cur.teardown_ops_links()   # 旧实例不再收视口事件
    return new


def rebuild_ops_delegate(table):
    """core.perf 全局刷新委托时调用。返回 True 表示该表的委托归本模块管，False 表示该表没装操作链接委托，交给通用逻辑处理。"""
    cur = getattr(table, "delegate", None)
    if not isinstance(cur, _OpsLinkMixin):
        return False
    # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
    lean = _lean_enabled()
    lean_cls, _plain_cls = _delegate_classes(table)
    # isinstance 返回布尔单例，与开关直接用 is 比较即等价于相等判断
    if lean is isinstance(cur, lean_cls):
        return True  # 形态已与开关一致，不必重建
    # 先把业务方法调用准备好，再接着处理中间变量计算，几步连着做完
    install_ops_links(table)
    vp = table.viewport()
    if vp is not None:
        vp.update()
    return True
