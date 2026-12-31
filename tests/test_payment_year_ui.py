"""离屏核对按年切换、催款文案和三个页签导出的账期。"""
import pytest
from openpyxl import load_workbook
from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication

from core.payment_ledger import Bill, Binding, CollectionView, CUTOVER, HISTORY, Ledger


@pytest.fixture
def hub(monkeypatch, tmp_path):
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
    session.ledger = Ledger(rows, {CUTOVER: [paid]})
    session.model = CollectionView(session.ledger)
    monkeypatch.setattr(PaymentPage, "apply_smooth_mode", lambda self: None)
    parent = PaymentHub(session=session)
    parent.tables_page.period_mode.setCurrentText("按年")
    yield parent
    parent.deleteLater()
    session.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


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
    rooms.after.click()
    assert all(p.annual.year == "2027" for p in hub.pages())
    assert len(tables.current_months) == 12 and not rooms.filtered_rows and not trials.filtered_rows
    assert other.rooms_page.annual.year == "2026" and len(other.tables_page.filtered_rows) == 1
    tables.before.click()
    tables._period_header(tables.headers.index("2026-11"))
    assert all(p.annual is None and p.month.currentText() == "2026-11" for p in hub.pages())
    assert not tables.wide.isHidden() and not trials.only.isHidden()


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
    assert read(rooms)[0]["欠费月份"] == "2026-11"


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


def test_year_menu_passes_only_selected_month_to_sync(hub, monkeypatch):
    from windows.payment.page import Action, RoundMenu

    page = hub.tables_page
    calls = []
    monkeypatch.setattr(page, "_sync_one", calls.append)

    def select(menu, position):
        choices = [a for a in menu.findChildren(Action) if a.text().startswith("2026-")]
        assert [a.text() for a in choices] == [CUTOVER]
        choices[0].trigger()

    monkeypatch.setattr(RoundMenu, "exec", select)
    page._sync()
    assert calls == [CUTOVER]
