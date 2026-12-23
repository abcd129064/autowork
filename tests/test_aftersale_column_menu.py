# -*- coding: utf-8 -*-
"""售后记录页「列显示设置」菜单回归测试

覆盖：勾选标识与文本纯净、连续点击不关菜单、最后一列防呆、底部命令可用态
与关闭语义、按钮 tooltip 动态化、键盘 Space/Enter 交互、delegate 对勾实绘。
全部 offscreen 离线运行；配置读写与 DB 加载均 monkeypatch 隔离，不写真实配置。
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtCore import QEvent, QPoint, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QKeyEvent, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QStyle, QStyleOptionViewItem, QWidget
from qfluentwidgets import MenuAnimationType
from qfluentwidgets.components.widgets.menu import DummyMenuAnimationManager as _DummyAni

from database import aftersale_db
from windows.aftersale.common import TABLE_COLUMNS, _COL_CHECK
from windows.aftersale.records.page import RecordsPage, _ColumnSettingsMenu

DEFAULT_HIDDEN = ["problem", "response_time"]


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication(sys.argv[:1])
    yield app


def _apply_isolated_patches(monkeypatch):
    saved = []
    monkeypatch.setattr(aftersale_db, "load_hidden_table_columns",
                        lambda: list(DEFAULT_HIDDEN))
    monkeypatch.setattr(aftersale_db, "default_hidden_table_columns",
                        lambda: list(DEFAULT_HIDDEN))
    monkeypatch.setattr(aftersale_db, "save_hidden_table_columns",
                        lambda keys: saved.append(list(keys)))
    monkeypatch.setattr(aftersale_db, "load_page_size", lambda: 60)
    monkeypatch.setattr(aftersale_db, "save_page_size", lambda _v: None)
    monkeypatch.setattr(aftersale_db, "auto_refresh_enabled", lambda: False)
    monkeypatch.setattr(RecordsPage, "_load", lambda self: None)
    monkeypatch.setattr(RecordsPage, "_load_cycles_then_data", lambda self: None)
    monkeypatch.setattr(RecordsPage, "_auto_refresh_tick", lambda self: None)
    return saved


@pytest.fixture()
def page_env(qapp, monkeypatch):
    """构造隔离的配置环境、记录页与菜单追踪，测试结束统一释放 Qt 对象。"""
    saved = _apply_isolated_patches(monkeypatch)

    page = RecordsPage()
    page._auto_timer.stop()
    menus = []

    def build_menu():
        menu = page._build_column_menu()
        menus.append(menu)
        return menu

    yield page, saved, build_menu, menus

    for m in menus:
        try:
            m.close()
            m.setParent(None)
            m.deleteLater()
        except RuntimeError:
            pass
    page.setParent(None)
    page.deleteLater()
    qapp.processEvents()


def _key_item(menu, key):
    """取指定数据列 key 对应的菜单行（QListWidgetItem）"""
    col_label = {k: h for k, h, _w in TABLE_COLUMNS}[key]
    for i in range(menu.view.count()):
        it = menu.view.item(i)
        act = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
        if act is not None and act.isCheckable() and act.text() == col_label:
            return it
    raise AssertionError(f"未找到列开关菜单项: {key}")


def _cmd_item(menu, text):
    """按显示文案取非 checkable 命令行"""
    for i in range(menu.view.count()):
        it = menu.view.item(i)
        act = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
        if act is not None and not act.isCheckable() and act.text() == text:
            return it
    raise AssertionError(f"未找到命令菜单项: {text}")


def _action_of(item):
    return item.data(Qt.ItemDataRole.UserRole)


def _column_of(key):
    keys = [k for k, _h, _w in TABLE_COLUMNS]
    return _COL_CHECK + 1 + keys.index(key)


def _send_key(view, key):
    ev = QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier)
    return QApplication.sendEvent(view, ev)


def test_1_checked_states_match_table_and_clean_text(page_env):
    page, _saved, build_menu, _menus = page_env
    menu = build_menu()
    t = page._table

    items = [_key_item(menu, key) for key, _h, _w in TABLE_COLUMNS]
    assert len(items) == 12
    checked_cnt = 0
    for key, label_text, _w in TABLE_COLUMNS:
        it = _key_item(menu, key)
        act = _action_of(it)
        assert act.isCheckable()
        assert act.isChecked() == (not t.isColumnHidden(_column_of(key)))
        # 勾选状态只由 delegate 绘制，文本本身不带前导空格、对勾或 emoji
        assert it.text() == label_text
        assert it.text() == act.text()
        assert it.text() == it.text().lstrip()
        if act.isChecked():
            checked_cnt += 1
        # 不设 icon，避免 qfw _hasItemIcon 给文本拼前导空格
        assert act.icon().isNull()

    assert checked_cnt == 10
    assert not _action_of(_key_item(menu, "problem")).isChecked()
    assert not _action_of(_key_item(menu, "response_time")).isChecked()
    assert isinstance(menu, _ColumnSettingsMenu)
    assert menu.accessibleName() == "列显示设置"
    assert menu.minimumWidth() >= 220
    # 新契约：无顶部标题头，12 个列开关 + 1 分隔线 + 2 个命令 = 15 行，第 0 行即列开关
    assert menu.view.count() == 15
    assert all(menu.view.itemWidget(menu.view.item(i)) is None
               for i in range(menu.view.count()))
    assert menu.view.item(0) is _key_item(menu, TABLE_COLUMNS[0][0])
    assert _action_of(menu.view.item(0)).isCheckable()


def test_2_continuous_clicks_keep_menu_open_and_sync(page_env):
    page, saved, build_menu, _menus = page_env
    menu = build_menu()
    menu.show()
    menu.view.adjustSize()
    menu.adjustSize()
    QApplication.processEvents()
    assert menu.isVisible()

    close_events = []
    menu.closedSignal.connect(lambda: close_events.append(1))
    t = page._table

    # 第 1 次：真实鼠标点击 viewport 行中心，验证信号链而非只测内部方法
    it_prob = _key_item(menu, "problem")
    pos = menu.view.visualItemRect(it_prob).center()
    QTest.mouseClick(menu.view.viewport(), Qt.MouseButton.LeftButton, pos=pos)
    QApplication.processEvents()
    assert t.isColumnHidden(_column_of("problem")) is False
    assert _action_of(it_prob).isChecked() is True
    assert menu.isVisible() and close_events == []

    # 第 2、3 次：连续点击其它列开关，菜单始终保留且勾选态与列显隐一致
    for key in ("problem", "response_time"):
        it = _key_item(menu, key)
        menu._onItemClicked(it)
        QApplication.processEvents()
        assert menu.isVisible() and close_events == []

    # 3 次点击合计：problem 点 2 次回到隐藏，response_time 点 1 次变为可见
    assert t.isColumnHidden(_column_of("problem")) is True
    assert t.isColumnHidden(_column_of("response_time")) is False
    assert _action_of(_key_item(menu, "problem")).isChecked() is False
    assert _action_of(_key_item(menu, "response_time")).isChecked() is True
    assert saved[-1] == ["problem"]


def test_3_last_checked_column_cannot_be_hidden(page_env):
    page, saved, build_menu, _menus = page_env
    t = page._table
    menu = build_menu()

    survivor_key = TABLE_COLUMNS[0][0]
    survivor_act = _action_of(_key_item(menu, survivor_key))
    # 依次取消其它所有当前勾选的列，把问题/响应之外的列隐藏到只剩 1 列
    for key, _h, _w in TABLE_COLUMNS:
        if key == survivor_key:
            continue
        it = _key_item(menu, key)
        if _action_of(it).isChecked():
            menu._onItemClicked(it)

    assert sum(1 for k, _h, _w in TABLE_COLUMNS
               if not t.isColumnHidden(_column_of(k))) == 1
    assert survivor_act.isChecked() is True
    assert survivor_act.isEnabled() is False
    item = _key_item(menu, survivor_key)
    assert not (item.flags() & Qt.ItemFlag.ItemIsEnabled)

    # 直接点禁用项不会把最后一列隐藏，也不会写配置
    before_saved = len(saved)
    menu._onItemClicked(item)
    assert t.isColumnHidden(_column_of(survivor_key)) is False
    assert survivor_act.isChecked() is True
    assert len(saved) == before_saved

    # 键盘路径对禁用项同样被拦下
    menu.view.setCurrentItem(item)
    _send_key(menu.view, Qt.Key.Key_Space)
    assert t.isColumnHidden(_column_of(survivor_key)) is False

    # 再勾上任一已隐藏列后，该列恢复可切换
    hidden_it = _key_item(menu, "problem")
    menu._onItemClicked(hidden_it)
    assert survivor_act.isEnabled() is True
    assert item.flags() & Qt.ItemFlag.ItemIsEnabled


def test_4_command_items_enablement_and_close_behavior(page_env):
    page, _saved, build_menu, _menus = page_env
    t = page._table

    # 默认紧凑集：显示全部列可用，恢复默认紧凑列不可用
    menu1 = build_menu()
    menu1.show()
    it_all = _cmd_item(menu1, "显示全部列")
    it_def = _cmd_item(menu1, "恢复默认紧凑列")
    assert _action_of(it_all).isEnabled() is True
    assert _action_of(it_def).isEnabled() is False

    # 点击可用的「显示全部列」：执行命令并关闭菜单，全部列可见
    menu1._onItemClicked(it_all)
    assert menu1.isVisible() is False
    assert all(not t.isColumnHidden(c) for c in page._column_index_map().values())
    assert _action_of(it_all).isChecked() is False  # 命令项本身非 checkable
    assert menu1._act_all.isEnabled() is False

    # 全显状态下重开菜单，「显示全部列」禁用；改变隐藏集合后「恢复默认」变为可用
    menu2 = build_menu()
    menu2.show()
    assert menu2._act_all.isEnabled() is False
    assert menu2._act_default.isEnabled() is True  # 全显 != 默认隐藏两项

    # 先打开一列再手动调页面方法制造非默认隐藏集合，验证 refresh_states 同步
    page._on_column_action("created_at", False)
    assert menu2._act_all.isEnabled() is True
    assert menu2._act_default.isEnabled() is True
    # 恢复到恰好默认两项隐藏时，「恢复默认紧凑列」回到禁用
    page._reset_default_columns()
    assert menu2._act_default.isEnabled() is False

    # 再点开若干隐藏列使隐藏集合偏离默认，点「恢复默认紧凑列」只隐藏默认两项
    menu2._onItemClicked(_key_item(menu2, "cause"))
    menu2._onItemClicked(_key_item(menu2, "solution"))
    assert menu2._act_default.isEnabled() is True
    it_def2 = _cmd_item(menu2, "恢复默认紧凑列")
    menu2._onItemClicked(it_def2)
    assert menu2.isVisible() is False
    hidden_now = sorted(k for k, col in page._column_index_map().items()
                        if t.isColumnHidden(col))
    assert hidden_now == sorted(DEFAULT_HIDDEN)


def test_5_columns_button_tooltip_updates(page_env):
    page, _saved, _build_menu, _menus = page_env
    btn = page._btn_columns
    assert "当前隐藏 2 列" in btn.toolTip()
    assert btn.accessibleName() == btn.toolTip()

    page._show_all_columns()
    assert "当前全部显示" in btn.toolTip()
    assert btn.accessibleName() == btn.toolTip()

    page._on_column_action("problem", False)
    assert "当前隐藏 1 列" in btn.toolTip()

    page._reset_default_columns()
    assert "当前隐藏 2 列" in btn.toolTip()


def test_6_keyboard_down_space_and_return_on_command(page_env):
    page, _saved, build_menu, _menus = page_env
    menu = build_menu()
    menu.show()
    t = page._table

    # 无标题头，打开定位在第 0 行的第一个 enabled 列开关
    first_key = TABLE_COLUMNS[0][0]
    assert menu.view.currentItem() is _key_item(menu, first_key)
    assert menu.view.currentRow() == 0

    # Key_Down 移到第二个数据列；Key_Space 切换勾选且不关闭菜单
    _send_key(menu.view, Qt.Key.Key_Down)
    second_key = TABLE_COLUMNS[1][0]
    assert menu.view.currentItem() is _key_item(menu, second_key)
    assert _send_key(menu.view, Qt.Key.Key_Space) is True
    assert t.isColumnHidden(_column_of(second_key)) is True
    assert _action_of(_key_item(menu, second_key)).isChecked() is False
    assert menu.isVisible() is True

    # Esc 不被自定义过滤器吞掉（交原生关闭）
    esc = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape,
                    Qt.KeyboardModifier.NoModifier)
    assert menu.eventFilter(menu.view, esc) is False

    # 当前行切到「显示全部列」命令项，Key_Return 执行命令并关闭菜单
    it_all = _cmd_item(menu, "显示全部列")
    menu.view.setCurrentItem(it_all)
    assert _send_key(menu.view, Qt.Key.Key_Return) is True
    assert menu.isVisible() is False
    assert all(not t.isColumnHidden(c) for c in page._column_index_map().values())


def test_7_delegate_paint_draws_visible_check(page_env):
    page, _saved, build_menu, _menus = page_env
    menu = build_menu()
    delegate = menu.view.itemDelegate()

    def render_item(item, mouse_over=False):
        img = QImage(220, 32, QImage.Format_ARGB32)
        img.fill(QColor(249, 249, 249, 255))
        p = QPainter(img)
        try:
            opt = QStyleOptionViewItem()
            opt.rect = QRectF(0, 0, 220, 32).toRect()
            opt.state = QStyle.StateFlag.State_Enabled
            if mouse_over:
                opt.state |= QStyle.StateFlag.State_MouseOver
            opt.fontMetrics = menu.view.fontMetrics()
            index = menu.view.model().index(menu.view.row(item), 0)
            # 直接 delegate.paint 必须不抛异常
            delegate.paint(p, opt, index)
        finally:
            p.end()
        return img

    checked_item = _key_item(menu, "created_at")
    unchecked_item = _key_item(menu, "problem")
    img_checked = render_item(checked_item)
    img_unchecked = render_item(unchecked_item)

    # 对勾区域（x=14..34）内勾选行与非勾选行像素必须存在明显差异
    diff_px = 0
    cyan_px = 0
    for y in range(32):
        for x in range(14, 35):
            cc = QColor(img_checked.pixel(x, y))
            uc = QColor(img_unchecked.pixel(x, y))
            if (abs(cc.red() - uc.red()) + abs(cc.green() - uc.green())
                    + abs(cc.blue() - uc.blue())) > 30:
                diff_px += 1
            # 对勾使用强调青（浅底深青 #007F8C 或深底 #00BCD4），G/B 明显高于 R
            if cc.green() > cc.red() + 20 and cc.blue() > cc.red() + 20:
                cyan_px += 1

    assert diff_px > 8, f"勾选与未勾选行图标区差异像素过少: {diff_px}"
    assert cyan_px > 8, f"未检测到强调青对勾像素: {cyan_px}"

    # 勾选行与未勾选行的文字左缘严格一致（QSS padding-left:36px 生效）
    menu.view.setGraphicsEffect(None)
    menu.show()
    QApplication.processEvents()
    view_img = menu.view.grab().toImage()
    left_edges = []
    for item in (checked_item, unchecked_item):
        r = menu.view.visualItemRect(item)
        bg = QColor(view_img.pixel(160, r.center().y()))
        xs = []
        for y in range(r.top() + 4, r.bottom() - 4):
            for x in range(34, 150):
                c = QColor(view_img.pixel(x, y))
                if (abs(c.red() - bg.red()) + abs(c.green() - bg.green())
                        + abs(c.blue() - bg.blue())) > 60:
                    xs.append(x)
        left_edges.append(min(xs) if xs else -1)
    assert left_edges[0] > 34 and left_edges[0] == left_edges[1], left_edges


@pytest.fixture()
def hosted_env(qapp, monkeypatch):
    """把 RecordsPage 放进固定 1100x760 宿主窗口，验证菜单位于主窗口可视矩形内。"""
    _apply_isolated_patches(monkeypatch)
    host = QWidget()
    host.resize(1100, 760)
    host.move(120, 80)
    host.show()
    page = RecordsPage()
    page._auto_timer.stop()
    page.setParent(host)
    page.setGeometry(0, 0, 1100, 760)
    page.show()
    qapp.processEvents()
    menus = []

    yield page, host, menus

    for m in menus:
        try:
            m.close()
            m.setParent(None)
            m.deleteLater()
        except RuntimeError:
            pass
    try:
        host.close()
        page.setParent(None)
        page.deleteLater()
        host.deleteLater()
    except RuntimeError:
        pass
    qapp.processEvents()


def _global_rect(widget):
    return QRect(widget.mapToGlobal(QPoint(0, 0)), widget.size())


def _assert_rect_inside(inner: QRect, outer: QRect):
    assert inner.left() >= outer.left(), f"{inner} 左越界 {outer}"
    assert inner.top() >= outer.top(), f"{inner} 上越界 {outer}"
    assert inner.right() <= outer.right(), f"{inner} 右越界 {outer}"
    assert inner.bottom() <= outer.bottom(), f"{inner} 下越界 {outer}"


def test_8_button_popup_opens_above_inside_host(hosted_env):
    page, host, menus = hosted_env
    assert page.window() is host
    host_rect = _global_rect(host)
    btn_tl = page._btn_columns.mapToGlobal(QPoint(0, 0))

    menu = page._open_column_menu_from_button()
    menus.append(menu)
    try:
        assert menu.isVisible() is True
        # MenuAnimationType.NONE 不启动位移动画
        assert isinstance(menu.aniManager, _DummyAni)
        menu_rect = _global_rect(menu)
        _assert_rect_inside(menu_rect, host_rect)
        # 向上弹：菜单底边在按钮顶边上方（约 6px 间距），而非跑到窗口下方
        assert menu_rect.bottom() < btn_tl.y()
        assert menu_rect.bottom() <= btn_tl.y() - 6
        assert abs(menu_rect.left() - btn_tl.x()) <= 8
        # 无标题头：首行直接是「填写时间」
        assert _action_of(menu.view.item(0)).text() == "填写时间"
    finally:
        menu.close()


def test_9_header_context_menu_near_bottom_clamped_inside_host(hosted_env):
    page, host, menus = hosted_env
    host_rect = _global_rect(host)

    # 靠近主窗口右下边缘的全局右键点：默认下方放不下应向上展开并夹进安全区
    near_bottom_right = QPoint(host_rect.right() - 30, host_rect.bottom() - 20)
    menu = page._popup_column_menu(near_bottom_right, from_button=False)
    menus.append(menu)
    try:
        menu_rect = _global_rect(menu)
        _assert_rect_inside(menu_rect, host_rect)
        assert menu_rect.top() < near_bottom_right.y()  # 向上展开
        # 纯几何辅助方法：直接对任意菜单实例算出的矩形也完整在宿主内
        menu2 = page._build_column_menu()
        menus.append(menu2)
        tl2 = page._calc_column_menu_top_left(
            menu2, QPoint(host_rect.right() + 200, host_rect.bottom() + 200),
            from_button=False)
        _assert_rect_inside(QRect(tl2, menu2.size()), host_rect)
        # 真实表头局部坐标入口同样走同一套主窗口内夹取逻辑
        page._open_column_menu(QPoint(5, 5))
        open_menu = page._column_menu_ref()
        menus.append(open_menu)
        _assert_rect_inside(_global_rect(open_menu), host_rect)
        open_menu.close()
    finally:
        menu.close()


def test_10_tiny_host_limits_menu_height_with_scroll(hosted_env):
    page, host, menus = hosted_env
    # 极小高度宿主：菜单自然高度放不下时必须收缩菜单自身高度，而不是伸出主窗口
    host.resize(900, 360)
    page.resize(900, 360)
    QApplication.processEvents()
    host_rect = _global_rect(host)

    menu = page._popup_column_menu(QPoint(0, 0), from_button=True)
    menus.append(menu)
    try:
        menu_rect = _global_rect(menu)
        _assert_rect_inside(menu_rect, host_rect)
        assert menu.height() <= host_rect.height() - 16
        assert menu.view.count() == 15
    finally:
        menu.close()
