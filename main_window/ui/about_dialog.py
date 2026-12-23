# -*- coding: utf-8 -*-
"""帮助 → 关于 对话框与依赖清单 re-export。

视觉与数据分别与底部「关于」页同源（about_view / about_data）；从 ui_mixin
迁出后旧导入路径（含 APP_VERSION 惰性属性、_links_html、ABOUT_* 常量）保持可用。
"""

from qfluentwidgets import MessageBoxBase

from core.design_tokens import DIALOG_SIZE, UI_V2
from core import version as _version

from .about_data import (ABOUT_LINKS, ABOUT_OSS_LIBS, ABOUT_OSS_LICENSES,  # noqa: F401
                         GITHUB_REPO, GPLV3_URL, links_html)  # noqa: F401
from .about_view import AboutView

__all__ = [
    "ABOUT_LINKS", "ABOUT_OSS_LIBS", "ABOUT_OSS_LICENSES", "APP_VERSION",
    "GITHUB_REPO", "GPLV3_URL", "AboutDialog",
]


def __getattr__(name):
    # 兼容旧 `from ...about_dialog import APP_VERSION`：取值时才触发 git 计算
    if name == "APP_VERSION":
        return _version.APP_VERSION
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


class AboutDialog(MessageBoxBase):
    """关于弹窗：复用 Watt Toolkit 式 AboutView（紧凑模式）展示版本与开源信息。"""

    def __init__(self, parent=None):
        # MessageBoxBase 构造会读 parent.width()，parent 为空时调用方需先包一层宿主
        super().__init__(parent)
        self.about_view = AboutView(self, compact=True, show_update=False)
        # 旧代码暴露过 titleLabel，指向设置页同款「关于」TitleLabel
        self.titleLabel = self.about_view.title_label
        self.viewLayout.addWidget(self.about_view, 1)

        s = UI_V2["space"]
        self.viewLayout.setContentsMargins(s["md"], s["md"], s["md"], s["md"])
        self.viewLayout.setSpacing(s["sm"])
        self.yesButton.setText("关闭")
        self.hideCancelButton()

        # MessageBoxBase 铺满 parent，内容卡是其中的 self.widget；限制卡片不超出宿主
        target_w, target_h = DIALOG_SIZE["M"]
        avail_w, avail_h = target_w, target_h
        if self.parent() is not None:
            # 下限只防非正尺寸：不能把最小档尺寸当 max 下限，否则小宿主里卡片反而超出宿主
            floor = UI_V2["size"]["control"]
            avail_w = min(target_w, max(floor, self.parent().width() - 2 * s["lg"]))
            avail_h = min(target_h, max(floor, self.parent().height() - 2 * s["lg"]))
        self.widget.setFixedSize(avail_w, avail_h)

    @staticmethod
    def _links_html(links) -> str:
        return links_html(links)
