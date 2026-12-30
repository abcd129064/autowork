"""复用 Fluent 内置静态图标的 SVG 解析结果。"""

from functools import lru_cache
from threading import get_ident, main_thread

from PySide6.QtCore import QRectF
from PySide6.QtSvg import QSvgRenderer
from qfluentwidgets import FluentIcon, Theme
from qfluentwidgets.common.icon import writeSvg


@lru_cache(maxsize=256)
def _renderer(path, indexes, attributes):
    # 缓存矢量源，绘制时仍使用当前的尺寸、缩放和透明度。
    data = writeSvg(path, indexes, **dict(attributes)).encode() if attributes else path
    svg = QSvgRenderer(data)
    return svg if svg.isValid() and not svg.animated() else None


def install_icon_cache(app):
    """仅在 GUI 线程复用 Fluent 自带资源，其他图标保留原有绘制路径。"""
    original = FluentIcon.render
    if getattr(original, "_aw_cached", False):
        return
    owner = main_thread().ident

    def render(self, painter, rect, theme=Theme.AUTO, indexes=None, **attributes):
        if get_ident() != owner:
            return original(self, painter, rect, theme, indexes, **attributes)

        # 路径区分明暗版本，改色图标还要区分着色的 path 序号和属性。
        path = self.path(theme)
        if path.startswith(":/qfluentwidgets/images/icons/") and path.endswith(".svg"):
            try:
                svg = _renderer(path, tuple(indexes or ()), tuple(attributes.items()))
            except TypeError:
                svg = None
            if svg is not None:
                svg.render(painter, QRectF(rect))
                return
        return original(self, painter, rect, theme, indexes, **attributes)

    render._aw_cached = True
    FluentIcon.render = render
    app.aboutToQuit.connect(_renderer.cache_clear)
