"""离屏核对按年切换、催款文案和三个页签导出的账期。"""
from dataclasses import replace
from datetime import date
from types import SimpleNamespace

import pytest
from openpyxl import load_workbook
from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel

from core.payment_ledger import Bill, Binding, CollectionView, CUTOVER, HISTORY, Ledger


@pytest.fixture
def hub(monkeypatch, tmp_path, formal_meta):
    from core import app_paths
    from database import backend, table_db

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setattr(app_paths, "get_app_dir", lambda: str(tmp_path))
    monkeypatch.setattr(table_db, "DB_PATH", str(tmp_path / "tables.db"))
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    monkeypatch.setattr(backend, "create_mysql_connection", lambda: pytest.fail("不应访问 MySQL"))
    app = QApplication.instance() or QApplication([])
    from windows.payment.hub import PaymentHub
    from windows.payment.page import PaymentPage
    from windows.payment.session import PaymentSession

    # 台账顺序和桌号顺序相反。两桌均欠十一月，二号桌还有九月欠款。
    rows = [Binding(n, "甲球房", "01", f"01-0{n}", f"C{n}", "小王", "月收", "生效中", "普通",
                    dict.fromkeys(HISTORY, "/")) for n in (3, 2)]
    for r in rows:
        r.history["2026-11"] = "未付"
    rows[1].history["2026-09"] = "未付"
    paid = Bill("B2", "C2", "甲球房", "", 1, "1", True, "350", "", pay_count=1)
    session = PaymentSession(None, tmp_path / "cache.json", tmp_path / "input.xlsx")
    session.sign_in("offline")
    session.ledger = Ledger(rows, {CUTOVER: [paid]}, table_meta=formal_meta(*rows))
    session.model = CollectionView(session.ledger)
    monkeypatch.setattr(PaymentPage, "apply_smooth_mode", lambda self: None)
    parent = PaymentHub(session=session)
    parent.tables_page.set_period(CUTOVER)
    parent.tables_page.period_mode.setCurrentText("按年")
    yield parent
    parent.deleteLater()
    session.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_open_uses_system_month_and_refresh_keeps_manual_period(hub, monkeypatch):
    from windows.payment import common

    # 一月已预取二月，三月重新打开缓存页时还没有三月的快照。
    today = date(2027, 1, 1)
    monkeypatch.setattr(common, "date", SimpleNamespace(today=lambda: today))
    session = hub.session
    session.ledger.snapshots.update({"2027-01": [], "2027-02": []})
    session.model = CollectionView(session.ledger)
    other = hub.create_popout(hub)
    assert all(p.month.currentText() == "2027-01" for p in other.pages())
    assert other.tables_page.sync.toolTip() == "同步 2026-12 至 2027-02 的账单"

    other.tables_page.set_period("2027-02")
    session.changed.emit(session.ledger, session.model)
    assert all(p.month.currentText() == "2027-02" for p in other.pages())
    assert all(p.annual.year == "2026" for p in hub.pages())

    hub.show()
    assert all(p.annual is None and p.month.currentText() == "2027-01" for p in hub.pages())
    hub.hide()
    today = date(2027, 3, 1)
    hub.show()
    assert all(p.month.currentText() == "2027-03" for p in hub.pages())
    assert hub.tables_page.sync.toolTip() == "同步 2027-02 至 2027-04 的账单"


def test_year_and_month_switch_across_tabs_and_independent_popout(hub):
    tables, rooms, trials = hub.pages()
    assert all(p.annual.year == "2026" for p in hub.pages())
    assert tables.current_months == [CUTOVER, *reversed(HISTORY)]
    assert [tables.table.horizontalHeaderItem(i).text() for i in tables.month_columns] == [
        f"{n}月" for n in range(12, 0, -1)]
    assert tables.wide.isHidden() and trials.only.isHidden()
    assert [c.number.text() for c in tables.cards] == ["2", "1", "2", "0"]
    assert len(rooms.filtered_rows) == len(trials.filtered_rows) == 1
    tables._filter_status(1)
    assert [r.no for r in tables.filtered_rows] == ["01-02"]
    hub.session.changed.emit(hub.session.ledger, hub.session.model)
    assert tables.annual.year == "2026" and len(tables.filtered_rows) == 1

    # 主窗口切年、回到月度时，已弹出的面板继续显示原有账期和筛选。
    other = hub.create_popout(hub)
    other.tables_page.copy_filters(tables)
    other.tables_page.set_period("2026")
    rooms.after.click()
    assert all(p.annual.year == "2027" for p in hub.pages())
    assert len(tables.current_months) == 12 and not rooms.filtered_rows and not trials.filtered_rows
    assert other.rooms_page.annual.year == "2026" and len(other.tables_page.filtered_rows) == 1
    tables.before.click()
    tables._period_header(tables.headers.index("2026-11"))
    assert all(p.annual is None and p.month.currentText() == "2026-11" for p in hub.pages())
    assert not tables.wide.isHidden() and not trials.only.isHidden()


def test_shared_summary_card_details_and_keyboard_filter(hub):
    from qfluentwidgets import CardWidget
    from windows.record_widgets import RecordTable

    page = hub.tables_page
    assert all(isinstance(p.table, RecordTable) for p in hub.pages())
    assert [c.detail.text() for c in page.cards] == [
        "1 家球房", "占全部桌台 50.0%", "可催款 1 家球房", "其中待核对 0 桌"]
    for card in page.cards:
        assert isinstance(card.surface, CardWidget) and 0 < card.surface.backgroundColor.alpha() < 255
        assert card.surface.testAttribute(Qt.WA_TransparentForMouseEvents)
        assert all(not label.pixmap() or label.pixmap().isNull() for label in card.findChildren(QLabel))
    QTest.keyClick(page.cards[1], Qt.Key_Space)
    assert page.status_index == 1 and len(page.filtered_rows) == 1
    assert page.cards[0].number.text() == "2"


def test_pending_desks_from_card_and_dropdown_replace_prior_status(hub):
    # 一笔账单对应两张待核对的桌，筛选结果按桌数计算。
    base = hub.session.ledger
    first, paid = base.bindings
    other = replace(first, row=4, no="01-04")
    bill, = base.snapshots[CUTOVER]
    pending = replace(bill, id="B3", contract=first.code, count=2, pay_count=1)
    ledger = Ledger([first, paid, other]).synced(CUTOVER, [bill, pending])
    hub.session.changed.emit(ledger, CollectionView(ledger))
    hub.show()
    page = hub.tables_page
    page.set_period(CUTOVER)
    page.cards[1].click()
    QApplication.processEvents()
    assert page.filtered_rows == [paid]
    assert page.pay_state.itemText(1) == "待核对"
    assert sum(page.pay_state.itemText(i) == "待核对" for i in range(page.pay_state.count())) == 1
    assert "其中待核对 2 桌" in page.cards[3].detail.text()
    QTest.mouseClick(page.cards[3].detail, Qt.LeftButton)
    assert page.pay_state.currentText() == "待核对" and page.status_index == 0
    assert page.filtered_rows == [first, other] and page.table.rowCount() == 2

    # 更换支付状态只解除卡片限制，保留销售、搜索和其他独立条件。
    page.cards[2].click()
    assert page.pay_state.currentIndex() == 0
    page.search.setText(other.no)
    page.owner.setCurrentText(other.owner)
    page.pay_state.setCurrentText("待核对")
    assert page.status_index == 0 and page.filtered_rows == [other]
    assert page.owner.currentText() == other.owner and page.search.text() == other.no
    page.copy_filters()
    assert page.pay_state.currentIndex() == 0 and len(page.filtered_rows) == 3


def test_pending_filter_matches_any_month_and_stays_selected_when_empty(hub):
    page = hub.tables_page
    ledger = hub.session.ledger
    row = ledger.bindings[1]
    row.history["2026-10"] = "待核对"
    hub.session.changed.emit(ledger, CollectionView(ledger))
    # 这张桌十二月已付、十一月未付，十月的待核对也要能独立筛到。
    page.cards[3].click()
    page.pay_state.setCurrentText("待核对")
    assert page.filtered_rows == [row] and page.status_index == 0
    page.set_period("2026-10")
    assert page.filtered_rows == [row]
    row.history["2026-10"] = "已付"
    hub.session.changed.emit(ledger, CollectionView(ledger))
    assert page.pay_state.currentText() == "待核对" and not page.filtered_rows
    assert page.table.rowCount() == 0 and "共 0 条" in page.info.text()
    assert page.cards[3].detail.text() == "其中待核对 0 桌"


def test_dragged_width_follows_field_across_month_and_year(hub):
    from core.design_tokens import WINDOW_MIN_H, WINDOW_MIN_W

    hub.resize(WINDOW_MIN_W, WINDOW_MIN_H)
    hub.show()
    page = hub.tables_page
    page.set_period(CUTOVER)
    QApplication.processEvents()
    table = page.table
    header = table.horizontalHeader()
    col = page.headers.index("桌号")
    start = QPoint(header.sectionViewportPosition(col) + header.sectionSize(col) - 1, header.height() // 2)
    width = table.columnWidth(col)
    end = start + QPoint(62, 0)
    QTest.mouseMove(header.viewport(), start)
    QTest.mousePress(header.viewport(), Qt.LeftButton, Qt.NoModifier, start)
    QTest.mouseMove(header.viewport(), end)
    QTest.mouseRelease(header.viewport(), Qt.LeftButton, Qt.NoModifier, end)
    assert table.columnWidth(col) == width + 62 and not page._sort_key

    # 展开月份会改变列的位置，两个视图中同一个月的宽度要分开记。
    table.setColumnWidth(page.headers.index(CUTOVER), 125)
    bar = table.horizontalScrollBar()
    bar.setValue(bar.maximum())
    offset = bar.value()
    page.wide.click()
    page._on_header_clicked(col)
    QApplication.processEvents()
    assert bar.value() == offset > 0 and table.columnWidth(col) == width + 62
    assert table.columnWidth(page.headers.index(CUTOVER)) == 125
    page.set_period("2026")
    assert table.columnWidth(col) == width + 62 and table.columnWidth(page.headers.index(CUTOVER)) != 125
    table.setColumnWidth(page.headers.index(CUTOVER), 110)
    page.set_period("2026-09")
    assert table.columnWidth(col) == width + 62 and table.columnWidth(page.headers.index(CUTOVER)) == 125
    page.set_period("2026")
    assert table.columnWidth(page.headers.index(CUTOVER)) == 110
    assert not hub.rooms_page.table.horizontalHeader().stretchLastSection()


def test_contract_icon_has_space_for_payment_status_in_both_views(hub, formal_meta, monkeypatch):
    from core import payment_contracts
    from windows.payment.common import SPACE

    class Today(date):
        @classmethod
        def today(cls):
            return cls(2027, 1, 16)

    # 生效合同已绑桌但没出账，三个字的支付状态与核对图标要在同一格中显示。
    monkeypatch.setattr(payment_contracts, "date", Today)
    page = hub.tables_page
    row = hub.session.ledger.bindings[0]
    meta = formal_meta(row, roster=[dict(id="1", name=row.no, roomName=row.club, roomCode=row.venue,
                                       status="0", feeStatus="0")],
                       equipments=[dict(tableNo=row.no, clubName=row.club, contractNo=row.code)])
    meta["contracts"][row.code].update(equipmentNum="1", payNum="1")
    assert hub.session.apply_local(Ledger([row]).synced(CUTOVER, [], meta))
    table = page.table
    for period in (CUTOVER, CUTOVER[:4]):
        page.set_period(period)
        col = page.headers.index(CUTOVER)
        normal = table.columnWidth(page.headers.index(HISTORY[-1]))
        item = table.item(0, col)
        assert item.text() == "未出账" and not item.icon().isNull()
        assert "核对出账周期" in item.toolTip()
        assert table.columnWidth(col) == normal + SPACE["lg"]
        table.setColumnWidth(col, normal)
        page._on_header_clicked(col)
        assert table.columnWidth(col) == normal


def test_compact_and_full_width_keep_month_and_manual_columns_visible(hub):
    from core.design_tokens import WINDOW_MIN_H, WINDOW_MIN_W

    # 预留主窗口导航和标题栏的空间，再检查实际可用的首屏。
    compact = (WINDOW_MIN_W - 49, WINDOW_MIN_H - 49)
    hub.resize(*compact)
    hub.show()
    page = hub.tables_page
    page.set_period(CUTOVER)
    QApplication.processEvents()
    table = page.table
    table.setColumnWidth(0, 215)
    for size in (compact, (1920, 1080), compact):
        hub.resize(*size)
        QApplication.processEvents()
        assert table.columnWidth(0) == 215
        assert table.viewport().width() >= table.columnViewportPosition(page.headers.index(CUTOVER)) + 88
        assert table.viewport().height() >= 4 * table.rowHeight(0)
        assert page.filter_bar.height() < 2 * page.search.height()
        assert page.heading.text() == "账期" and page.heading.y() < page.cards[0].y()
        assert page.wide.geometry().bottom() < page.cards[0].y()
        assert page.rect().contains(page.action_bar.geometry())
        assert not page.filter_bar.geometry().intersects(page.action_bar.geometry())
        assert (page.action_bar.y() > page.filter_bar.y() + page.search.height()) == (size == compact)
        assert not page.table.geometry().intersects(page.details.geometry())
        assert not any("background:" in w.styleSheet() for w in (hub, *hub.pages()))
        if size != compact:
            assert table.horizontalHeader().length() == table.viewport().width()


def test_year_exports_all_filtered_rows_and_monthly_reminder(hub, monkeypatch, tmp_path):
    from windows.payment.page import QFileDialog, ReminderDialog

    tables, rooms, trials = hub.pages()
    tables.page_size = 1
    tables._on_header_clicked(tables.headers.index("未付月数"))
    assert len(tables.group_rows) == 1 and len(tables.filtered_rows) == 2
    drafts = []
    monkeypatch.setattr(ReminderDialog, "present", lambda dialog: drafts.append(dialog.copy_text))
    rooms._open(0, -1)
    assert "2026-09　01-02\n2026-11　01-02、01-03" in drafts[0]
    assert "2026-12" not in drafts[0]
    rooms.table.cellClicked.emit(0, rooms.headers.index("未付桌号"))
    assert rooms.table.rowCount() == 4

    monkeypatch.setattr("core.utils.show_info_bar", lambda *args, **kwargs: None)

    def read(page):
        path = tmp_path / f"{page.view}.xlsx"
        monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(path), ""))
        page._export()
        book = load_workbook(path)
        headers, *values = list(book.active.values)
        book.close()
        return [dict(zip(headers, row, strict=True)) for row in values]

    first, second = read(tables)
    assert first["桌号"] == "01-03" and second["桌号"] == "01-02"
    assert all(m in first for m in [*HISTORY, CUTOVER]) and "2027-01" not in first
    assert first["销售负责人"] == "小王" and second["已付月数"] == "1"
    assert second[CUTOVER] == "已付" and second["未付月数"] == "2"
    room, = read(rooms)
    assert room["未付桌数"] == "2" and room["欠费月份"] == "2026-09、2026-11"
    assert room["分月未付桌号"] in drafts[0]
    assert read(trials)[0]["已付月份"] == CUTOVER
    rooms.search.setText("01-03")
    rooms._reset()
    assert rooms.table.rowCount() == 1 and rooms.table.columnSpan(0, 0) == 1
    assert read(rooms)[0]["欠费月份"] == "2026-11"


def test_unpaid_room_rows_only_open_the_matching_desk_month(hub, monkeypatch):
    from windows.payment.page import MonthDetailDialog, ReminderDialog

    page = hub.rooms_page
    table = page.table
    column = page.headers.index("未付桌号")
    drafts, opened = [], []
    monkeypatch.setattr(ReminderDialog, "present", lambda d: drafts.append(d.copy_text))
    monkeypatch.setattr(MonthDetailDialog, "present", lambda d: opened.append((d.row.no, d.month)))
    assert not table.item(0, column).icon().isNull()
    table.cellClicked.emit(0, column)
    table.cellDoubleClicked.emit(0, column)
    assert not drafts and not opened
    assert [table.item(i, 0).text().split("\t")[:3] for i in range(1, 4)] == [
        ["01-02", "未付", "2026-11"], ["01-02", "未付", "2026-09"], ["01-03", "未付", "2026-11"]]
    assert "台账编号 C2" in table.item(2, 0).text()
    table.cellClicked.emit(2, 0)
    assert opened == [("01-02", "2026-09")]
    table.setCurrentCell(2, 0)
    page.details.click()
    assert len(drafts) == 1 and "2026-11　01-02、01-03" in drafts[0]

    # 切换账期后重新展开，只保留所选月份仍在催款范围的桌台。
    page.set_period("2026-09")
    assert table.rowCount() == 1
    table.setCurrentCell(0, page.headers.index("未付桌号"))
    QTest.keyClick(table, Qt.Key.Key_Space)
    assert table.rowCount() == 2 and "01-02" in table.item(1, 0).text()
    QTest.keyClick(table, Qt.Key.Key_Return)
    assert table.rowCount() == 1


def test_room_expansion_keeps_group_selection_widths_and_pagination(hub, monkeypatch, formal_meta):
    from windows.payment.page import ReminderDialog

    # 一笔未付账单覆盖两桌。已付桌不列入子行，整笔应付不当作单台租金。
    rows, bills = [], []
    for i in range(3):
        name = f"球房{i}"
        rows.extend(Binding(i * 3 + j, name, str(i), f"{i}-{j}", f"C{i}", "小陈", "月收", "生效中",
                            "普通", {}) for j in (1, 2))
        bills.append(Bill(str(i + 1), f"C{i}", name, "", 2, "0", False, "700", "", rent="350", pay_count=2))
    rows.append(Binding(21, "球房0", "0", "0-3", "P", "小陈", "月收", "生效中", "普通", {}))
    bills.append(Bill("21", "P", "球房0", "", 1, "1", False, "350", "", pay_count=1))
    page = hub.rooms_page
    page.page_size = 2
    page.set_period(CUTOVER)
    assert hub.session.apply_local(Ledger(rows).synced(CUTOVER, bills, formal_meta(*bills)))
    table = page.table
    column = page.headers.index("未付桌号")
    width = table.columnWidth(column) + 40
    table.setColumnWidth(column, width)
    drafts = []
    monkeypatch.setattr(ReminderDialog, "present", lambda d: drafts.append(d.copy_text))
    assert table.rowCount() == 2 and page._total_pages() == 2
    table.cellClicked.emit(0, column)
    table.cellClicked.emit(3, column)
    assert table.rowCount() == 6 and len(page.filtered_rows) == 3 and page._total_pages() == 2
    line = table.item(1, 0).text()
    assert "合同编号 C0" in line and "账单 ID 1" in line and "单台月租 350 元" in line and "700" not in line
    assert "0-3" not in table.item(0, column).text()
    table.cellDoubleClicked.emit(3, 0)
    assert len(drafts) == 1 and "球房1" in drafts[0]
    table.cellClicked.emit(0, column)
    assert table.rowCount() == 4 and table.item(1, 0).text() == "球房1"
    assert table.columnSpan(2, 0) == table.columnCount()
    table.horizontalHeader().sectionClicked.emit(column)
    assert table.rowCount() == 2 and table.columnWidth(column) == width
    table.cellClicked.emit(0, column)
    page.next.click()
    assert table.rowCount() == 1 and table.item(0, 0).text() == "球房2"
    assert table.columnWidth(column) == width and table.columnSpan(0, 0) == 1


def test_last_room_expands_inside_the_viewport(hub, formal_meta):
    # 末行已处于原滚动范围的底部，展开后应同时看到球房和它的未付桌台。
    page = hub.rooms_page
    hub.switchTo(page)
    hub.resize(1000, 600)
    hub.show()
    page.set_period("2026-11")
    rows = [Binding(i, f"球房{i}", str(i), f"{i}-01", f"C{i}", "小陈", "月收", "生效中",
                    "普通", {"2026-11": "未付"}) for i in range(1, 21)]
    assert hub.session.apply_local(Ledger(rows, table_meta=formal_meta(*rows)))
    table = page.table
    table.scrollToBottom()
    QApplication.processEvents()
    assert table.verticalScrollBar().value() == table.verticalScrollBar().maximum() > 0
    last = table.rowCount() - 1
    arrow = table.item(last, page.headers.index("未付桌号"))
    QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=table.visualItemRect(arrow).center())
    QApplication.processEvents()
    assert table.rowCount() == len(rows) + 1
    for i in (last, last + 1):
        assert table.viewport().rect().contains(table.visualItemRect(table.item(i, 0)))


def test_desk_edit_updates_annual_and_monthly_exports_and_reminders(hub, monkeypatch, tmp_path):
    from windows.payment.page import QFileDialog

    session = hub.session
    page, rooms, _ = hub.pages()
    row = session.ledger.bindings[0]
    month = HISTORY[-1]
    assert session.apply_local(session.model.with_history_edit(row, month, "已付"))
    assert session.apply_local(session.model.with_remark(row, "收款已确认"))
    assert page.annual.paid_months(row) == [month] and rooms.annual.due_months(row) == []
    assert [card.number.text() for card in page.cards] == ["2", "2", "1", "0"]

    monkeypatch.setattr("core.utils.show_info_bar", lambda *args, **kwargs: None)
    for period in ("2026", month):
        page.set_period(period)
        path = tmp_path / f"{period}.xlsx"
        monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(path), ""))
        page._export()
        book = load_workbook(path)
        header, *data = book.active.values
        book.close()
        result = next(dict(zip(header, values, strict=True)) for values in data if values[header.index("桌号")] == row.no)
        assert result["备注"] == "收款已确认" and result[month] == "已付"
        if period == month:
            assert result["Excel 原值"] == "未付" and result["来源"] == "人工修正"
            assert "人工修正" in page.origin.text()


def test_sheet_month_only_uses_confirmed_settlements_for_channels_and_export(hub, monkeypatch, tmp_path):
    from windows.payment.page import QFileDialog

    # 同一历史月，一桌有已核实的补缴，另一桌的明细与订单矛盾。
    month = HISTORY[-1]
    base = hub.session.ledger
    paid = replace(base.snapshots[CUTOVER][0], id="11", channel="WX_PAY", order_no="O11")
    disputed = replace(paid, id="12", contract="C3", channel="ALI_PAY", issue="跨月账单与订单支付状态不一致")
    ledger = replace(base, related_bills={month: [paid, disputed]})
    hub.session.changed.emit(ledger, CollectionView(ledger))
    page = hub.tables_page
    page.set_period(month)
    assert page.origin.text() == "表格预填、接口补缴"
    assert page.channel.count() == 2 and page.channel.itemText(1) == "微信"
    assert page.pending.isHidden() and [card.number.text() for card in page.cards] == ["2", "1", "1", "0"]
    assert page.model.groups(month)[2] == [[base.bindings[0]]]

    path = tmp_path / "history.xlsx"
    monkeypatch.setattr("core.utils.show_info_bar", lambda *args, **kwargs: None)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(path), ""))
    page._export()
    book = load_workbook(path)
    header, *data = book.active.values
    book.close()
    assert "待核原因" not in header
    first, second = [dict(zip(header, values, strict=True)) for values in data]
    assert first[month] == "已付" and first["来源"] == "接口补缴" and first["订单号"] == "O11"
    assert second[month] == "未付" and second["来源"] == "表格预填" and not second["订单号"]
    assert first["Excel 原值"] == second["Excel 原值"] == "未付"


def test_year_has_distinct_full_partial_and_missing_months(hub):
    session = hub.session
    bill = Bill("D2", "C2", "甲球房", "", 1, "1", False, "350", "", pay_count=1)
    ledger = Ledger(session.ledger.bindings, {"2027-01": []}, related_bills={"2027-02": [bill]})
    session.changed.emit(ledger, CollectionView(ledger))
    page = hub.tables_page
    page.set_period("2027")
    assert page.origin.text() == "完整账期 1/12　部分账单 1 个月"
    assert page.annual.payment(page.group_rows[0], "2027-02") == "已付"
    assert page.annual.payment(page.group_rows[1], "2027-02") == "待同步"
    assert page.annual.payment(page.group_rows[0], "2027-03") == "待同步"
    assert not hub.rooms_page.filtered_rows


def test_year_menu_selects_the_center_month_for_sync(hub, monkeypatch):
    from windows.payment.page import Action, RoundMenu

    page = hub.tables_page
    calls = []
    monkeypatch.setattr(page, "_sync_one", calls.append)

    def select(menu, position):
        choices = [a for a in menu.findChildren(Action) if a.text().startswith("2026-")]
        assert [a.text() for a in choices] == [CUTOVER]
        choices[0].trigger()

    monkeypatch.setattr(RoundMenu, "exec", select)
    assert page.sync.text() == "同步账单" and "前后各一个月" in page.sync.toolTip()
    page._sync()
    assert calls == [CUTOVER]
    page.set_period(CUTOVER)
    assert page.sync.toolTip() == "同步 2026-12 至 2027-01 的账单"
