# -*- coding: utf-8 -*-
"""摸鱼阅读器 biquge.mom 接口通道离线单测：全部隔离 moyu_state 与网络，不写真实状态文件。"""
import base64
import json
import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtWidgets import QApplication

import windows.management.moyu_widgets as mw


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication(sys.argv[:1])


@pytest.fixture(autouse=True)
def mem_state(monkeypatch, tmp_path):
    store = {}
    monkeypatch.setattr(mw, "_state_path", lambda: str(tmp_path / "moyu_state.json"))
    monkeypatch.setattr(mw, "load_moyu_state", lambda: dict(store))
    monkeypatch.setattr(mw, "save_moyu_state", lambda patch: store.update(patch))
    monkeypatch.setattr(mw, "show_info_bar", lambda *a, **k: None)
    return store


def _sample_txt():
    lines = ["荒凉的街道上，一只丧尸正在无意识地游荡着，远处传来模糊的嘶吼声。",
             "他微微咧着嘴，一双泛红的眼睛里透出寒光，手里紧紧握着一把短刀。"] * 5
    return "\n".join(lines)


def test_mom_parse_target_and_host_detection():
    assert mw._mom_parse_target("https://www.biquge.mom/reader?novelId=525&chapter=1") == (525, 1)
    assert mw._mom_parse_target("https://www.biquge.mom/reader?novelId=525&chapter=37") == (525, 37)
    assert mw._mom_parse_target("https://www.biquge.mom/novel?id=525") == (525, 1)
    assert mw._mom_parse_target("https://www.biquge.mom/book/525/") == (525, 1)
    assert mw._mom_parse_target("biquge.mom/reader?novelId=525&chapter=2") == (525, 2)
    assert mw._mom_parse_target("525") == (525, 1)
    assert mw._mom_parse_target("https://www.biquge.mom/") == (0, 1)
    assert mw._mom_parse_target("我的女友是丧尸") == (0, 1)
    assert mw._is_mom_url("https://www.biquge.mom/reader?novelId=525&chapter=1")
    assert not mw._is_mom_url("https://www.biquge.com/123/456.html")


def test_mom_token_reference_vector_and_roundtrip():
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    tk = mw._mom_token({"id": 525, "chapterid": 1})
    assert tk == "gI/N+G39LDyyK1HxW0HayOiGSVUstYFQCaVod+3nuZ0="
    assert "+" in tk or "/" in tk or tk.endswith("=")

    params = {"id": 99999, "chapterid": 128}
    raw_ct = base64.b64decode(mw._mom_token(params))
    h = mw._MOM_MD5_HEX
    dec = Cipher(algorithms.AES(h[16:32].encode()), modes.CBC(h[:16].encode())).decryptor()
    padded = dec.update(raw_ct) + dec.finalize()
    unpadder = padding.PKCS7(128).unpadder()
    raw = unpadder.update(padded) + unpadder.finalize()
    assert json.loads(raw.decode("utf-8")) == params


def test_mom_parse_chapter_filters_short_and_polluted():
    good = {"chaptername": "第1章 尸偶", "txt": _sample_txt(), "cs": "1395", "title": "我的女友是丧尸"}
    ch = mw._mom_parse_chapter(good, 1)
    assert ch is not None and ch["title"] == "第1章 尸偶" and ch["total"] == 1395
    assert "荒凉的街道上" in ch["text"]

    assert mw._mom_parse_chapter({"txt": "太短了"}, 1) is None
    polluted = {"chaptername": "第2章", "txt": "bqgcp " + "正常长度填充字符" * 30}
    assert mw._mom_parse_chapter(polluted, 2) is None


def test_mom_fetch_worker_uses_api_and_maps_source_book_id(monkeypatch, qapp):
    calls = []
    upstream_txt = _sample_txt()
    names = [f"第{i}章 测试标题{i}" for i in range(1, 1396)]

    def fake_fetch_text(self, url, params=None):
        calls.append((url, params))
        if url.endswith("/assets/site.js"):
            return 'window.SITE = {"DATA_BASE": "/d/test123"};', url
        if url.endswith("novel-detail-meta.json"):
            return json.dumps({"bucketSize": 900, "maxId": 9999999}), url
        if url.endswith("novel-details-0.json"):
            return json.dumps([{"id": 525, "title": "我的女友是丧尸",
                                "source_book_id": "8888", "chapter_count": 1395}]), url
        if url.endswith("/api/chapter"):
            payload = json.loads(mw._base64_b64decode(params["token"]))
            assert payload["id"] == 8888 and payload["chapterid"] == 1
            return json.dumps({"chaptername": "第1章 尸偶", "txt": upstream_txt,
                               "cs": 1395, "title": "我的女友是丧尸"}), url
        if url.endswith("/api/booklist"):
            return json.dumps({"list": names}), url
        raise AssertionError(f"unexpected url: {url}")

    def _decode_payload(b64s):
        # 与 _mom_token 对称的解包，确认 worker 传给 requests params 的 token 是未 URL 转义的原始 Base64
        from cryptography.hazmat.primitives import padding
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        h = mw._MOM_MD5_HEX
        dec = Cipher(algorithms.AES(h[16:32].encode()), modes.CBC(h[:16].encode())).decryptor()
        ct = dec.update(base64.b64decode(b64s)) + dec.finalize()
        u = padding.PKCS7(128).unpadder()
        raw = u.update(ct) + u.finalize()
        return raw.decode("utf-8")

    monkeypatch.setattr(mw, "_base64_b64decode", _decode_payload, raising=False)
    monkeypatch.setattr(mw._FetchWorker, "_fetch_text", fake_fetch_text)

    oks, errs = [], []
    w = mw._FetchWorker("https://www.biquge.mom/reader?novelId=525&chapter=1")
    w.ok.connect(oks.append)
    w.failed.connect(errs.append)
    w.run()

    assert not errs and len(oks) == 1
    r = oks[0]
    assert r["title"] == "第1章 尸偶" and r["book_title"] == "我的女友是丧尸"
    assert "荒凉的街道上" in r["text"] and "字号" not in r["text"] and "目录收藏" not in r["text"]
    assert r["url"] == mw._mom_reader_url(525, 1)
    assert r["prev_url"] == ""
    assert r["next_url"] == mw._mom_reader_url(525, 2)
    assert len(r["chapters"]) == 1395
    assert r["chapters"][0] == ("第1章 测试标题1", mw._mom_reader_url(525, 1))
    assert not any("/reader?" in u for u, _ in calls), "不应去拉静态 HTML 阅读页壳"


def test_mom_fetch_worker_failed_signal_on_bad_chapter(monkeypatch, qapp):
    monkeypatch.setattr(mw._FetchWorker, "msleep", lambda self, ms: None)

    def fake_fetch_text(self, url, params=None):
        if url.endswith("/assets/site.js"):
            raise RuntimeError("skip meta")
        if url.endswith("/api/chapter"):
            return json.dumps({"chaptername": "第1章", "txt": "空"}), url
        if url.endswith("/api/booklist"):
            return json.dumps({"list": []}), url
        raise AssertionError(url)

    monkeypatch.setattr(mw._FetchWorker, "_fetch_text", fake_fetch_text)
    oks, errs = [], []
    w = mw._FetchWorker("https://www.biquge.mom/reader?novelId=525&chapter=1")
    w.ok.connect(oks.append)
    w.failed.connect(errs.append)
    w.run()

    assert oks == [] and len(errs) == 1
    assert "暂时读不到" in errs[0]


def test_mom_search_worker_progressive_dedup_and_limit(qapp):
    base = f"{mw._MOM_SITE}{mw._MOM_DATA_BASE_FALLBACK}"
    shards = {
        0: [{"id": 1, "t": "我的女友是丧尸", "a": "黑暗荔枝", "ch": 1395},
            {"id": 2, "t": "无关小说", "a": "张三", "ch": 100},
            {"id": 3, "t": "丧尸末日同人", "a": "李四", "ch": 50, "s": "41nr"}],
        1: [{"id": 1, "t": "我的女友是丧尸", "a": "黑暗荔枝", "ch": 1395},
            {"id": 4, "t": "僵尸先生外传", "a": "丧尸爱好者", "ch": 200}],
        2: [], 3: [], 4: [],
    }

    def fake_get_text(url):
        if url.endswith("/assets/site.js"):
            return f'{{"DATA_BASE": "{mw._MOM_DATA_BASE_FALLBACK}"}}'
        if url.endswith("/search-meta.json"):
            return json.dumps({"chunks": 5})
        for i, rows in shards.items():
            if url.endswith(f"/search-docs-{i}.json"):
                return json.dumps(rows)
        raise RuntimeError("boom")

    events, errs = [], []
    w = mw._MomSearchWorker("丧尸", get_text=fake_get_text)
    w.batch.connect(lambda items, scanned, total_n, done: events.append((items, scanned, total_n, done)))
    w.failed.connect(errs.append)
    w.run()

    assert not errs and events and events[-1][3] is True
    items = events[-1][0]
    ids = [it["id"] for it in items]
    assert ids == [1, 4], "应保留标题或作者命中项，去重并过滤 41nr 下线源"

    capped = []
    w2 = mw._MomSearchWorker("丧尸", get_text=fake_get_text, limit=1)
    w2.batch.connect(lambda items, scanned, total_n, done: capped.append((items, done)))
    w2.run()
    assert len(capped[-1][0]) == 1 and capped[-1][1] is True


def test_reader_widget_input_routing_and_nav(qapp):
    w = mw.MoyuReaderWidget()
    try:
        monkeypatch_start = mw._FetchWorker.start
        mw._FetchWorker.start = lambda self: None
        w._load_url("525")
        assert w._url_edit.text() == "https://www.biquge.mom/reader?novelId=525&chapter=1"
        assert not w._url_edit.isEnabled()
        w._finish_fetch(w._fetch_worker)
        assert w._url_edit.isEnabled()
        mw._FetchWorker.start = monkeypatch_start

        calls = {"load": [], "search": []}
        orig_load = w._load_url
        w._load_url = lambda u, quiet=False: calls["load"].append(u)
        w._search_books = lambda q="": calls["search"].append(q)

        w._url_edit.setText("我的女友是丧尸")
        w._fetch_web()
        assert calls["search"] == ["我的女友是丧尸"] and not calls["load"]

        w._url_edit.setText("https://www.biquge.mom/reader?novelId=525&chapter=2")
        w._fetch_web()
        assert calls["load"] == ["https://www.biquge.mom/reader?novelId=525&chapter=2"]

        w._load_url = orig_load
        w._on_fetch_ok({
            "url": mw._mom_reader_url(525, 2),
            "title": "第2章 穿越危险区",
            "book_title": "我的女友是丧尸",
            "text": _sample_txt(),
            "prev_url": mw._mom_reader_url(525, 1),
            "next_url": mw._mom_reader_url(525, 3),
            "chapters": [("第1章", mw._mom_reader_url(525, 1)),
                         ("第2章 穿越危险区", mw._mom_reader_url(525, 2)),
                         ("第3章", mw._mom_reader_url(525, 3))],
        })
        assert w._url_edit.text() == mw._mom_reader_url(525, 2)
        assert w._btn_prev.isEnabled() and w._btn_next.isEnabled() and w._btn_toc.isEnabled()
        assert mw._chapter_key(w._url_edit.text()) == "mom:525:2"
        assert mw._chapter_key(w._chapters[1][1]) == "mom:525:2"
        assert "荒凉的街道上" in w._browser.toPlainText()
        assert w._lbl_source.toolTip().startswith("第2章 穿越危险区 · 我的女友是丧尸")
    finally:
        w.close()
        w.deleteLater()
        qapp.processEvents()


def test_reader_font_buttons_change_actual_text_and_web_layout(qapp, tmp_path):
    from PySide6.QtCore import Qt

    w = mw.MoyuReaderWidget()
    try:
        w._on_fetch_ok({
            "url": mw._mom_reader_url(525, 1),
            "title": "第1章 尸偶",
            "book_title": "我的女友是丧尸",
            "chapter_num": 1,
            "total": 1395,
            "text": "段落一内容用于检查字号与段间距是否真实生效。\n\n段落二内容用于检查分段留白。",
            "prev_url": "",
            "next_url": mw._mom_reader_url(525, 2),
            "chapters": [("第1章 尸偶", mw._mom_reader_url(525, 1))],
        })
        qapp.processEvents()
        doc = w._browser.document()

        h1 = doc.findBlockByNumber(0)
        sub = doc.findBlockByNumber(1)
        p1 = doc.findBlockByNumber(2)
        assert h1.text() == "第1章 尸偶"
        assert h1.blockFormat().alignment() == Qt.AlignmentFlag.AlignHCenter
        assert sub.text() == "我的女友是丧尸 · 第 1 / 1,395 章"
        assert sub.blockFormat().alignment() == Qt.AlignmentFlag.AlignHCenter
        assert sub.blockFormat().bottomMargin() > 20.0

        fs0 = w._font_size
        assert h1.charFormat().fontPointSize() == float(fs0 + 6)
        assert p1.charFormat().fontPointSize() == float(fs0)
        assert p1.blockFormat().bottomMargin() > 10.0
        assert p1.blockFormat().lineHeight() == pytest.approx(190.0, abs=1.0)
        assert h1.blockFormat().textIndent() == 0.0, "居中标题不应有首行缩进"
        assert p1.blockFormat().textIndent() == pytest.approx(fs0 * 8 / 3, abs=0.6), "正文段落首行应缩进 2 字宽"

        w._btn_font_plus.click()
        qapp.processEvents()
        p1_big = w._browser.document().findBlockByNumber(2)
        assert w._font_size == fs0 + 1
        assert p1_big.charFormat().fontPointSize() == float(fs0 + 1), "点 A+ 后正文真实字号必须增加"
        assert w._browser.document().findBlockByNumber(0).charFormat().fontPointSize() == float(fs0 + 7)

        w._btn_font_minus.click()
        w._btn_font_minus.click()
        qapp.processEvents()
        assert w._browser.document().findBlockByNumber(2).charFormat().fontPointSize() == float(fs0 - 1)

        txt_path = tmp_path / "sample.txt"
        txt_path.write_text("纯文本第一段，用于验证 TXT 也能调字号。\n\n纯文本第二段。", encoding="utf-8")
        w._load_txt(str(txt_path))
        qapp.processEvents()
        assert w._browser.document().findBlockByNumber(0).charFormat().fontPointSize() == float(w._font_size)
        assert w._browser.document().findBlockByNumber(0).text() == "纯文本第一段，用于验证 TXT 也能调字号。"
    finally:
        w.close()
        w.deleteLater()
        qapp.processEvents()


def test_reader_arrow_keys_navigation_and_dark_palette(qapp):
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent

    w = mw.MoyuReaderWidget()
    try:
        w._prev_url = mw._mom_reader_url(525, 1)
        w._next_url = mw._mom_reader_url(525, 3)
        w._url_edit.setText(mw._mom_reader_url(525, 2))
        seen = []
        w._load_url = lambda u, quiet=False: seen.append(u)

        QApplication.sendEvent(w._browser, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Right,
                                                     Qt.KeyboardModifier.NoModifier))
        QApplication.sendEvent(w._browser, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Left,
                                                     Qt.KeyboardModifier.NoModifier))
        assert seen == [w._next_url, w._prev_url]

        w._stack.setCurrentIndex(1)
        QApplication.sendEvent(w._browser, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Right,
                                                     Qt.KeyboardModifier.NoModifier))
        assert len(seen) == 2, "老板键伪装视图下方向键不应触发翻章"

        assert mw._reader_palette(False, True)["bg"] == "#15120c"
        assert "#f7f1e3" in mw._reader_palette(True, False)["bg"]
    finally:
        w._stack.setCurrentIndex(0)
        w.close()
        w.deleteLater()
        qapp.processEvents()
