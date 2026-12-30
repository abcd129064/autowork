"""离屏核对内置图标的复用、主题、局部改色和缩放。"""
import os
from concurrent.futures import ThreadPoolExecutor

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication
from qfluentwidgets import FluentIcon, Theme

from core.fluent_icons import _renderer, install_icon_cache


@pytest.fixture
def cached_icons(monkeypatch):
    # 补丁只在当前测试生效，后续用例仍走库原有的绘制路径。
    app = QApplication.instance() or QApplication([])
    original = FluentIcon.render
    monkeypatch.setattr(FluentIcon, "render", original)
    _renderer.cache_clear()
    install_icon_cache(app)
    yield original
    app.aboutToQuit.disconnect(_renderer.cache_clear)
    _renderer.cache_clear()


def _paint(render, theme, dpr=1.0, **attributes):
    image = QImage(48, 48, QImage.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(dpr)
    image.fill(Qt.transparent)
    with QPainter(image) as painter:
        painter.setOpacity(0.75)
        render(FluentIcon.HOME, painter, QRectF(3.5, 3, 18, 18), theme, **attributes)
    return image


def test_svg_reuse_keeps_theme_tint_and_fractional_dpi(cached_icons):
    render = FluentIcon.render
    install_icon_cache(QApplication.instance())
    assert FluentIcon.render is render
    for theme in (Theme.LIGHT, Theme.DARK):
        for attrs in ({}, {"indexes": [0], "fill": "red"}):
            for dpr in (1.0, 1.5):
                assert _paint(render, theme, dpr, **attrs) == _paint(cached_icons, theme, dpr, **attrs)
    info = _renderer.cache_info()
    assert info.misses == 4 and info.hits == 4 and info.maxsize == 256


def test_worker_never_reuses_gui_renderer(cached_icons):
    expected = _paint(FluentIcon.render, Theme.LIGHT)
    info = _renderer.cache_info()
    with ThreadPoolExecutor(max_workers=1) as pool:
        image = pool.submit(_paint, FluentIcon.render, Theme.LIGHT).result()
    assert image == expected
    assert _renderer.cache_info() == info
