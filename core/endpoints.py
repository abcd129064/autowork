# -*- coding: utf-8 -*-
"""远端服务默认地址常量：运行时代码统一从这里取，避免同一公网地址散落多处各自改。"""

DEFAULT_SERVER_HOST = "49.235.34.253"
DEFAULT_SERVER_BASE_URL = f"http://{DEFAULT_SERVER_HOST}"
DEFAULT_UPDATE_BASE_URL = f"{DEFAULT_SERVER_BASE_URL}/update"
