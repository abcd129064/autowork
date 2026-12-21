# -*- coding: utf-8 -*-
"""球桌管理导出 Excel（xlsx）回归

锁定：
- 导出按钮/方法改为 xlsx，文件对话框默认 .xlsx 且无后缀时自动补；
- 查询仍走 unpaged 全量通道并带上当前筛选条件；
- 球桌号「9-8」「290-00」等文本按字符串 + '@' 格式写入，不被 Excel 识别成日期/数值；
- 派生列 frps在线 不参与导出。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")
pytest.importorskip("openpyxl")

from openpyxl import load_workbook


def test_write_table_xlsx_keeps_text_numbers_as_strings(tmp_path):
    import windows.management.table_page as tp

    path = str(tmp_path / "球桌数据.xlsx")
    rows = [
        {"name": "9-8", "roomName": "甲球房", "onlineStatusName": "运行中",
         "todesk_id": "122338457", "remark": "=SUM(1,2)",
         "snk_code": "SNK1", "code": "290-00"},
        {"name": "290-00", "roomName": "乙球房", "onlineStatusName": "空闲",
         "todesk_id": "123456789", "remark": "", "snk_code": "",
         "code": ""},
    ]
    keys = ["name", "roomName", "onlineStatusName", "todesk_id", "remark",
            "snk_code", "code"]
    header = ["球桌号", "球房名称", "在线状态", "ToDesk号", "备注",
              "SNK标识", "设备编码"]
    assert tp._write_table_xlsx(path, header, keys, rows) == 2

    wb = load_workbook(path)
    ws = wb.active
    assert ws.title == "球桌数据"
    assert [c.value for c in ws[1]] == header
    assert ws.freeze_panes == "A2"
    a2 = ws.cell(row=2, column=1)
    # 9-8 必须保持字符串且单元格标文本格式，Excel 打开时不会变成日期
    assert a2.value == "9-8"
    assert isinstance(a2.value, str)
    assert a2.data_type == "s"
    assert a2.number_format == "@"
    g2 = ws.cell(row=2, column=7)
    assert g2.value == "290-00" and g2.number_format == "@"
    # '=' 开头文本不能被写成公式
    e2 = ws.cell(row=2, column=5)
    assert e2.value == "=SUM(1,2)"
    assert e2.data_type == "s"
    assert ws.cell(row=3, column=1).value == "290-00"
    wb.close()


def test_on_export_query_skips_frps_and_reports_success(tmp_path, monkeypatch):
    import windows.management.table_page as tp

    path = str(tmp_path / "out.xlsx")
    captured = []
    monkeypatch.setattr(tp, "_show_export_bar",
                        lambda host, p, n: captured.append((p, n)))
    rows = [{"name": "9-8", "roomName": "甲球房", "onlineStatusName": "运行中",
             "frps_online": "在线"}]
    tp.TablePage._on_export_query(object(), (1, rows), path)
    assert captured == [(path, 1)]
    wb = load_workbook(path)
    ws = wb.active
    headers = [c.value for c in ws[1]]
    assert "球桌号" in headers
    assert "frps在线" not in headers  # 派生列无 DB 字段，不导出
    name_col = headers.index("球桌号") + 1
    assert ws.cell(row=2, column=name_col).value == "9-8"
    assert ws.cell(row=2, column=name_col).number_format == "@"
    wb.close()


def test_export_xlsx_dialog_defaults_to_xlsx_and_unpaged(tmp_path, monkeypatch):
    import windows.management.table_page as tp

    shown = {}

    def _fake_dialog(parent, title, default, flt):
        shown.update(title=title, default=default, flt=flt)
        return (str(tmp_path / "球桌数据_2026-12-22"), "")  # 无后缀

    monkeypatch.setattr(tp.QFileDialog, "getSaveFileName", _fake_dialog)

    class _Sig:
        def __init__(self):
            self.slots = []

        def connect(self, slot):
            self.slots.append(slot)

    class _FakeWorker:
        def __init__(self, func, *args, **kwargs):
            self.func = func
            self.args = args
            self.kwargs = kwargs
            self.result_ready = _Sig()
            self.error = _Sig()
            self.started = False

        def isRunning(self):
            return False

        def start(self):
            self.started = True

    monkeypatch.setattr(tp, "_DBQueryWorker", _FakeWorker)

    class _Search:
        def text(self):
            return " 球房甲 "

    class _Host:
        _search_edit = _Search()
        _export_worker = None
        _ver_err = ""
        _show_test = True
        _show_manual = True
        _show_tuidan = False

        def _version_args(self):
            return ("200072", "contains", False)

        def _status_filter(self):
            return "运行中"

    host = _Host()
    tp.TablePage._export_xlsx(host)
    assert shown["default"].endswith(".xlsx")
    assert "*.xlsx" in shown["flt"]
    assert "CSV" not in shown["title"] and "Excel" in shown["title"]
    w = host._export_worker
    assert isinstance(w, _FakeWorker) and w.started is True
    assert w.func.__name__ == "query_page"
    assert w.args[2] == "球房甲"
    assert w.kwargs["unpaged"] is True
    assert w.kwargs["online_status"] == "运行中"
    assert w.kwargs["include_test"] is True and w.kwargs["include_tuidan"] is False
    assert w.kwargs["version_kw"] == "200072"


def test_device_export_query_writes_xlsx_text_codes(tmp_path, monkeypatch):
    import windows.management.device_page as dp

    path = str(tmp_path / "设备状态.xlsx")
    captured = []
    monkeypatch.setattr(dp, "_show_export_bar",
                        lambda host, p, n: captured.append((p, n)))
    rows = [{
        "device_code": "00122338457", "table_id": "532-03",
        "club_name": "明星台球", "status": "使用", "pic_total": 0,
        "normal_count": 0, "except_count": 0, "operation_count": 0,
        "accuracy_count": 0, "already_count": 0, "rubbish_count": 0,
        "operation_rate": "0.0%", "error_rate": "0.0%",
    }]
    dp.DevicePage._on_export_query(object(), (1, rows), path, "xqzg")
    assert captured == [(path, 1)]
    wb = load_workbook(path)
    ws = wb.active
    assert ws.title == "设备状态"
    headers = [c.value for c in ws[1]]
    assert headers[0] == "设备编码"
    assert "球桌号码" in headers
    assert ws.freeze_panes == "A2"
    id_col = headers.index("球桌号码") + 1
    cell = ws.cell(row=2, column=id_col)
    assert cell.value == "532-03" and cell.data_type == "s"
    assert cell.number_format == "@"
    code = ws.cell(row=2, column=1)
    assert code.value == "00122338457" and code.number_format == "@"
    rate = ws.cell(row=2, column=headers.index("操作率") + 1)
    assert rate.value == "0.0%" and rate.number_format == "@"
    wb.close()


def test_device_export_xlsx_dialog_and_source_queries(tmp_path, monkeypatch):
    import windows.management.device_page as dp

    shown = []

    def _fake_dialog(parent, title, default, flt):
        shown.append((title, default, flt))
        return (str(tmp_path / "设备状态导出"), "")  # 无后缀自动补

    monkeypatch.setattr(dp.QFileDialog, "getSaveFileName", _fake_dialog)

    class _Sig:
        def connect(self, slot):
            pass

    class _FakeWorker:
        def __init__(self, func, *args, **kwargs):
            self.func = func
            self.args = args
            self.kwargs = kwargs
            self.result_ready = _Sig()
            self.error = _Sig()
            self.started = False

        def isRunning(self):
            return False

        def start(self):
            self.started = True

    monkeypatch.setattr(dp, "_DBQueryWorker", _FakeWorker)

    class _Search:
        def text(self):
            return " 明 "

    class _Host:
        _export_worker = None
        _sort_key = "error_rate"
        _sort_desc = True
        _search_edit = _Search()

        def __init__(self, src):
            self._src = src

        def _active_source(self):
            return self._src

        def _current_date(self):
            return "2026/12/21"

        def _info_raise(self):
            return 0

    host = _Host("kd")
    dp.DevicePage._export_xlsx(host)
    title, default, flt = shown[-1]
    assert "Excel" in title and "*.xlsx" in flt
    assert default.endswith(".xlsx") and "2026-12-21" in default
    w = host._export_worker
    assert isinstance(w, _FakeWorker) and w.started
    assert w.func.__name__ == "query_kd_page"
    assert w.args[2] == "明" and w.args[3] == "2026/12/21"
    assert w.kwargs["unpaged"] is True

    host = _Host("xqzg")
    dp.DevicePage._export_xlsx(host)
    assert shown[-1][1].startswith("设备状态_") and shown[-1][1].endswith(".xlsx")
    w = host._export_worker
    assert w.func.__name__ == "query_xqzg_page"
    assert w.args[2] == "明" and w.kwargs["unpaged"] is True
