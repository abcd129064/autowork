# -*- coding: utf-8 -*-
"""「关于」页与「关于」弹窗共用的链接、开放源代码库与许可证数据。

纯数据模块：不 import Qt 控件、不触发 core.version 的 git 子进程，保证
主窗口启动懒加载与离线单测都可以安全导入。URL 口径以仓库既有常量、各包
METADATA（Project-URL / Home-page）、licenses/INDEX.md 与上游 package.json 为准。
"""

from __future__ import annotations

from html import escape

GITHUB_REPO = "https://github.com/abcd129064/autowork"
GPLV3_URL = "https://www.gnu.org/licenses/gpl-3.0.html"

# 链接区 URL 条目（保持 (标题, url) 二元组兼容 ui_mixin re-export 与旧测试）；
# 页内「许可证目录」「复制版本信息」属于本地动作，由视图单独追加，不混进本表。
ABOUT_LINKS = [
    ("源代码 (GitHub)", GITHUB_REPO),
    ("问题反馈 (Issues)", f"{GITHUB_REPO}/issues"),
    ("更新日志 (Commits)", f"{GITHUB_REPO}/commits"),
    ("许可证 (GPLv3)", GPLV3_URL),
    ("Fluent 组件文档", "https://qfluentwidgets.com/"),
    ("Qt for Python 文档", "https://doc.qt.io/qtforpython"),
]

# (名称, 上游地址, 许可证标识)：许可证以 licenses/INDEX.md 为准，
# 版本相关组件的实测版本不在此处写死，由视图运行时读取。
_OSS_SOURCE = [
    ("PySide6 (Qt for Python)", "https://www.qt.io/qt-for-python", "GPL-3.0"),
    ("PySide6-Fluent-Widgets (GPLv3)",
     "https://github.com/zhiyiYo/PyQt-Fluent-Widgets", "GPL-3.0"),
    ("paramiko", "https://github.com/paramiko/paramiko", "LGPL-2.1"),
    ("darkdetect", "https://github.com/albertosottile/darkdetect", "BSD-3-Clause"),
    ("PyInstaller", "https://github.com/pyinstaller/pyinstaller", "GPL-2.0+ 例外（打包期）"),
    ("requests", "https://github.com/psf/requests", "Apache-2.0"),
    ("urllib3", "https://github.com/urllib3/urllib3", "MIT"),
    ("openpyxl", "https://foss.heptapod.net/openpyxl/openpyxl", "MIT"),
    ("numpy", "https://github.com/numpy/numpy", "BSD 等多重许可"),
    ("pandas", "https://github.com/pandas-dev/pandas", "BSD-3-Clause"),
    ("opencv-python", "https://github.com/opencv/opencv-python", "Apache-2.0"),
    ("Pillow", "https://github.com/python-pillow/Pillow", "MIT-CMU"),
    ("pymysql", "https://github.com/PyMySQL/PyMySQL", "MIT"),
    ("openai", "https://github.com/openai/openai-python", "Apache-2.0"),
    ("pygwalker", "https://github.com/Kanaries/pygwalker", "Apache-2.0"),
    ("bcrypt", "https://github.com/pyca/bcrypt/", "Apache-2.0"),
    ("lxml", "https://github.com/lxml/lxml", "BSD-3-Clause"),
    ("fastapi", "https://github.com/fastapi/fastapi", "MIT"),
    ("uvicorn", "https://github.com/Kludex/uvicorn", "BSD-3-Clause"),
    ("trafilatura", "https://github.com/adbar/trafilatura", "上游 LICENSE（待补）"),
    ("ECharts", "https://echarts.apache.org/", "Apache-2.0"),
    ("frp", "https://github.com/fatedier/frp", "Apache-2.0"),
    ("vue-pure-admin", "https://github.com/pure-admin/vue-pure-admin", "MIT"),
]

# 参考 Watt Toolkit 按名称字母序排列，长列表扫读定位更稳
ABOUT_OSS_LIBS = sorted(
    [(title, url) for title, url, _lic in _OSS_SOURCE],
    key=lambda item: item[0].lower(),
)
ABOUT_OSS_LICENSES = {title: lic for title, _url, lic in _OSS_SOURCE}


def links_html(links) -> str:
    """把 [(标题, url), ...] 拼成竖线分隔的富文本链接串（兼容旧 AboutDialog）。"""
    items = [
        f'<a href="{escape(str(url), quote=True)}">{escape(str(title))}</a>'
        for title, url in links
    ]
    return "&nbsp;&nbsp;|&nbsp;&nbsp;".join(items)
