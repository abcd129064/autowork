# -*- coding: utf-8 -*-
"""球桌数据 API 异步请求 Worker

包含三个 Worker：
    - TableFetchWorker: 球桌列表接口 xqzg.newbv.cn:15082（无认证，后台管理系统同源后端）
    - SnookerOmFetchWorker: 新球房运维管理后台接口 xqzg.newbv.cn（Session + CSRF 认证）
    - DevicesFetchWorker: 球房运维管理后台接口 kd.newbv.cn:30005（JWT Bearer Token 认证）

三个接口的认证方式互不兼容，因此各自维护一份登录与重登逻辑，没有抽公共基类：
硬合并会把「Session + CSRF」和「JWT Bearer」的差异挤进同一段条件分支，可读性更差。
统一约定：网络异常都在 Worker 内转成 error 信号，不让异常穿出 run() 打断 Qt 事件循环。
"""

import json
import os

import requests
from PySide6.QtCore import QThread, Signal

# ==================== 配置读取 ====================

def _load_api_credentials():
    """从配置门面 credentials 域读取 API 账号密码配置（敏感字段透明解密）"""
    # 延迟到调用时 import：core.app_settings 会触发配置加载与 DPAPI 解密，
    # 放到模块顶层会让「仅 import 本模块」的场合也白付这笔开销。
    from core import app_settings
    return app_settings.get("api_credentials") or {}


def _load_toggle_config() -> dict:
    """读取 ToDesk 开关轮询参数（merged 配置顶层 todesk_toggle 域）"""
    from core import app_settings
    try:
        merged = app_settings.get_merged() or {}
    except Exception:
        # 配置读写异常不应打断 ToDesk 开关，退回空配置由调用方使用内置默认值
        merged = {}
    cfg = merged.get("todesk_toggle")
    return cfg if isinstance(cfg, dict) else {}


def get_active_api_source() -> str:
    """读取当前启用的设备数据源（'kd' / 'xqzg'），默认 kd"""
    src = str(_load_api_credentials().get("active_source", "kd")).lower()
    # 配置里写了未知值（历史拼写或大小写错误）时退回 kd，保证取数链路不中断
    return src if src in ("kd", "xqzg") else "kd"


# ==================== 原有接口（billiard listext） ====================

# 球桌列表接口：无认证，靠固定查询条件筛选，分页参数在 _fetch_page 里单独拼。
# 2026-12-21 迁移：旧 wechat2-billiard.newbv.cn 证书过期（2026-12-20 到期），
# 服务已并入后台管理系统同源后端；admin-billiard.newbv.cn 证书/反代尚未配好
# （实测 502），故走 xqzg 域名 + 15082 端口（与 admin 前端 baseUrl 同源）。
# 明文 HTTP 为服务端现状（同 kd 接口）；本接口无认证凭据，无凭据泄露面。
BASE_URL = "http://xqzg.newbv.cn:15082/prod-api/api/billiardtable/listext"
DEFAULT_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "User-Agent": "AutoWork/1.0",
    # version 是接口自己的版本协商字段，不是 AutoWork 的版本号，改动会影响返回结构
    "version": "1.4.0",
}


def _ssl_error_msg(exc: Exception, host: str) -> str:
    """SSL 证书失败的专用文案。SSLError 是 ConnectionError 子类，必须先于它捕获，
    否则证书过期会被误报成「请检查网络」，把排查方向带偏到本机网络。"""
    text = str(exc)
    if "certificate has expired" in text:
        return (f"服务器证书已过期（{host}），非本机网络问题，"
                "请联系服务端管理员续期证书")
    if "CERTIFICATE_VERIFY_FAILED" in text:
        return (f"服务器证书校验失败（{host}），非网络连通问题，"
                "请检查服务端证书配置")
    return f"SSL 连接失败（{host}）: {text[:120]}"


class TableFetchWorker(QThread):
    """异步拉取全量球桌数据（循环分页直至拉完，写入本地库）

    首页请求后读取接口返回的 total，若超过单页 pageSize 则自动翻页
    继续拉取，避免数据超过 1000 条时后续记录被静默遗漏。

    翻页上限 _MAX_PAGES 是防御性约束：接口若把 total 报成异常大的值，
    没有上限会一直翻到超时，界面表现为「刷新永远转圈」。

    Signals:
        result_ready(list): 全量数据列表
        error(str): 错误信息
    """
    result_ready = Signal(list)
    error = Signal(str)

    # 单页大小与最大页数保护（防止接口异常导致死循环）
    _PAGE_SIZE = 1000
    _MAX_PAGES = 50

    # 除分页参数外的固定查询条件：接口按「字段存在且为空」判断不筛选，
    # 缺字段会改变返回集合，所以这里必须把字段全部显式置空。
    _FIXED_PARAMS = {
        "roomName": "", "roomInfo": "", "roomStatus": "",
        "calculated": "", "sales": "", "code": "",
        "name": "", "deviceVersion": "", "tableType": "",
        "contractStatus": "", "feeStatus": "",
        "startTime": "", "endTime": "",
        "billingStartDate": "", "billingEndDate": "",
        "contractEndStartDate": "", "contractEndEndDate": "",
        "startLastPlay": "", "endLastPlay": "",
        "status": "", "unlinedays": "", "nomatchdays": "",
        "onlineStatus": "",
    }

    def __init__(self, parent=None):
        super().__init__(parent)

    def _fetch_page(self, page_no: int) -> dict:
        """拉取单页数据，返回接口 data 字段（含 lists/total）"""
        params = {"pageNo": page_no, "pageSize": self._PAGE_SIZE}
        # 固定查询条件与分页参数合并：接口要求全量字段，缺省会改变返回结果
        params.update(self._FIXED_PARAMS)
        resp = requests.get(BASE_URL, params=params,
                            headers=DEFAULT_HEADERS, timeout=20)
        # 先判 HTTP 再解析 JSON：网关报错时响应是 HTML，直接 .json() 抛的解析异常
        # 对用户毫无信息量，raise_for_status 才能给出 4xx/5xx 这样的有效线索。
        resp.raise_for_status()
        payload = resp.json()
        if payload.get("code") != 200:
            # 业务层错误码（非 HTTP 状态码）：接口约定 code=200 才算成功
            raise RuntimeError(payload.get('msg', '未知错误'))
        return payload.get("data") or {}

    def run(self):
        """首页拿 total 后循环翻页拉全（空页/超最大页数即停）"""
        try:
            # 首页：拿到 total 与首批数据（接口返回字段名为 count）
            inner = self._fetch_page(1)
            rows = list(inner.get("lists") or [])
            # 兼容两种字段命名：新接口返回 count，旧版可能叫 total
            total = inner.get("count") or inner.get("total")
            # total 可能为字符串，统一转 int；无法解析时按已拉取数量处理
            try:
                total = int(total)
            except (TypeError, ValueError):
                total = len(rows)

            # 循环翻页直至拉全（以「已请求页数 × 每页条数」是否覆盖 total 为准）
            page = 1
            while page * self._PAGE_SIZE < total and page < self._MAX_PAGES:
                if self.isInterruptionRequested():
                    break  # 面板关闭/刷新时停止继续拉取（避免 API 慢时堆积卡顿）
                page += 1
                inner = self._fetch_page(page)
                batch = inner.get("lists") or []
                if not batch:  # 接口提前返回空页，避免死循环
                    break
                rows.extend(batch)

            self.result_ready.emit(rows)
        # 超时与连接失败分开给提示，用户能据此判断是接口慢还是网络断了；
        # 其余异常保留原文，便于定位接口改版或字段缺失。
        except requests.exceptions.Timeout:
            self.error.emit("请求超时（20秒），请检查网络后重试")
        except requests.exceptions.SSLError as e:
            self.error.emit(_ssl_error_msg(e, "xqzg.newbv.cn:15082"))
        except requests.exceptions.ConnectionError:
            self.error.emit("网络连接失败，请检查网络")
        except Exception as e:
            self.error.emit(f"获取数据失败: {e}")


# ==================== 接口1: xqzg.newbv.cn（Session 认证） ====================

# 接口1 各端点都以 / 结尾：Django 的 APPEND_SLASH 会对无斜杠路径回 301，
# 而 requests 跟随 301 时会把 POST 降级成 GET，登录会静默失败。
API1_BASE = "https://xqzg.newbv.cn"
API1_LOGIN_URL = f"{API1_BASE}/api/rbac/auth/login/"
API1_DATA_URL = f"{API1_BASE}/api/snooker_om/status/"
API1_MIGRATE_URL = f"{API1_BASE}/api/snooker_om/migrate_image/"


class SnookerOmFetchWorker(QThread):
    """异步拉取接口1数据（Session + CSRF 认证，支持过期自动重登录）

    构造参数里带 page/pagesize 而不是只用类常量，是为了让设置页能临时调小页大小
    排查接口超时；正常流程走默认值即可。

    Signals:
        result_ready(list): 拉取到的全量记录列表（自动按 total 翻页拉全，
            即接口 results 键的全部内容；单页 detail 数据不再透出）
        error(str): 错误信息
    """
    result_ready = Signal(list)
    error = Signal(str)

    # 单页大小与最大页数保护（防止接口异常导致死循环）
    _PAGE_SIZE = 1000
    _MAX_PAGES = 50

    def __init__(self, file_path="", page=1, pagesize=1000,
                 username=None, password=None, parent=None):
        super().__init__(parent)
        self.file_path = file_path
        # 页码按 1 基约定传入；run 里还会 max(1, ...) 兜底，防止调用方传 0
        self.page = page
        self.pagesize = pagesize
        # 优先使用传入参数，否则从配置文件读取
        creds = _load_api_credentials()
        api1_cfg = creds.get("api1", {})
        self.username = username or api1_cfg.get("username", "")
        self.password = password or api1_cfg.get("password", "")

    def _login(self):
        """登录获取 session，返回 requests.Session 或 None"""
        session = requests.Session()
        try:
            resp = session.post(API1_LOGIN_URL, json={
                "username": self.username,
                "password": self.password,
            }, timeout=15)
            if resp.status_code == 200:
                return session
        except requests.exceptions.RequestException:
            pass
        # 失败统一返回 None：调用方只区分「登录成功/失败」，网络错误与凭据错误的
        # 后续动作相同（提示检查账号密码），没必要在这里分类。
        return None

    def run(self):
        """登录 → 拉数据，401/403 自动重登重试一次；按接口 total 循环翻页拉全

        首页拿 total 后自动翻页（与 TableFetchWorker 同策略），避免设备数
        超过单页 pagesize 时后续记录被静默遗漏。
        """
        try:
            if not self.username or not self.password:
                self.error.emit("接口1账号密码未配置，请在 settings.json 的 api_credentials.api1 中填写")
                return

            session = self._login()
            if session is None:
                self.error.emit("接口1登录失败，请检查账号密码")
                return

            # file_path 是服务端图片目录的日期前缀（形如 2026/08/02），空串表示不限目录
            base_params = {
                "file_path": self.file_path,
                "page": self.page,
                "pagesize": self.pagesize,
            }
            rows = []
            page = max(1, self.page)
            # 以「已请求页数 × 每页条数」是否覆盖 total 为准，翻页直至拉全
            while page - self.page < self._MAX_PAGES:
                if self.isInterruptionRequested():
                    break  # 面板关闭/刷新时停止继续拉取（避免 API 慢时堆积卡顿）
                params = dict(base_params, page=page)
                resp = session.get(API1_DATA_URL, params=params, timeout=30)

                # Session 过期，自动重新登录重试一次
                if resp.status_code in (401, 403):
                    session = self._login()
                    if session is None:
                        self.error.emit("接口1 Session 过期且重新登录失败")
                        return
                    resp = session.get(API1_DATA_URL, params=params, timeout=30)

                # 重登后仍然失败就抛给外层统一报错，避免带着失效 session 继续翻页
                resp.raise_for_status()
                data = resp.json()
                batch = data.get("results") or []
                if not batch:  # 接口提前返回空页，避免死循环
                    break
                rows.extend(batch)
                # total 可能为字符串，统一转 int；无法解析时按已拉取数量处理
                try:
                    total = int(data.get("total") or 0)
                except (TypeError, ValueError):
                    total = len(rows)
                if page * int(self.pagesize) >= total:
                    break
                page += 1

            self.result_ready.emit(rows)

        except requests.exceptions.Timeout:
            self.error.emit("接口1请求超时（30秒），请检查网络")
        except requests.exceptions.SSLError as e:
            self.error.emit(_ssl_error_msg(e, "xqzg.newbv.cn"))
        except requests.exceptions.ConnectionError:
            self.error.emit("接口1网络连接失败")
        except Exception as e:
            self.error.emit(f"接口1获取数据失败: {e}")


# ==================== 接口2: kd.newbv.cn:30005（JWT 认证） ====================

# 接口2 走明文 HTTP + 非标端口 30005，凭据在链路上不做加密，
# 这是服务端现状，客户端无法单独改成 HTTPS。
API2_BASE = "http://kd.newbv.cn:30005"
API2_LOGIN_URL = f"{API2_BASE}/api/getAccessToken/"
API2_DATA_URL = f"{API2_BASE}/api/devices/status/"
API2_MIGRATE_URL = f"{API2_BASE}/api/devices/migrate_image/"

# 分类目录映射：库里存中文名（界面展示用），服务器按英文目录名落盘；
# 迁移接口两端都要传路径，所以下面还维护了反向映射。
CATEGORY_DIRS = {
    "正常": "normal",
    "操作": "except",
    "待处理": "pending",
    "使用": "operation",
    "精度": "accuracy",
    "问题": "already",
    "废弃": "rubbish",
}
# 反向映射：服务器目录名 → 中文名
DIR_CATEGORIES = {v: k for k, v in CATEGORY_DIRS.items()}


class DevicesFetchWorker(QThread):
    """异步拉取接口2设备状态（JWT 认证，Token 过期自动重登，支持关键词搜索）

    keyword 非空时由服务端过滤，本地不做二次筛选：服务端的 total 已经是匹配数，
    翻页逻辑因此对「全量」和「搜索结果」共用同一套代码。

    Signals:
        result_ready(list): 拉取到的全量记录列表（自动按 total 翻页拉全，
            即接口 lists 键的全部内容）
        error(str): 错误信息
    """
    result_ready = Signal(list)
    error = Signal(str)

    # 单页大小与最大页数保护（防止接口异常导致死循环）
    _PAGE_SIZE = 1200
    _MAX_PAGES = 50

    def __init__(self, file_path="", page=1, pagesize=1200, keyword="",
                 username=None, password=None, parent=None):
        super().__init__(parent)
        self.file_path = file_path
        self.page = page
        self.pagesize = pagesize
        # 搜索关键词：非空时拼入请求 URL，服务端只返回匹配设备
        self.keyword = str(keyword or "").strip()
        # 优先使用传入参数，否则从配置文件读取
        creds = _load_api_credentials()
        api2_cfg = creds.get("api2", {})
        self.username = username or api2_cfg.get("username", "")
        self.password = password or api2_cfg.get("password", "")
        self._token = None

    def _login(self):
        """登录获取 JWT access token，成功返回 token 字符串，失败返回 None"""
        try:
            resp = requests.post(API2_LOGIN_URL, json={
                "username": self.username,
                "password": self.password,
            }, timeout=15)
            if resp.status_code == 200:
                data = resp.json()
                self._token = data.get("access")
                return self._token
        except requests.exceptions.RequestException:
            pass
        return None

    def run(self):
        """登录拿 token → 拉设备状态，401 自动重登重试一次；按 total 循环翻页拉全

        首页拿 total 后自动翻页，避免设备数超过单页 pagesize 时后续记录
        被静默遗漏（keyword 搜索时 total 为匹配数，同样翻页拉全）。
        """
        try:
            if not self.username or not self.password:
                self.error.emit("接口2账号密码未配置，请在 settings.json 的 api_credentials.api2 中填写")
                return

            # 获取 token
            token = self._login()
            if not token:
                self.error.emit("接口2登录失败，请检查账号密码")
                return

            base_params = {
                "file_path": self.file_path,
                "page": self.page,
                "pagesize": self.pagesize,
            }
            # 搜索状态：携带 keyword 参数，服务端只返回匹配设备
            # （requests 的 params 字典自动做 URL 编码，中文等字符安全转义）
            if self.keyword:
                base_params["keyword"] = self.keyword

            rows = []
            page = max(1, self.page)
            # 以「已请求页数 × 每页条数」是否覆盖 total 为准，翻页直至拉全
            while page - self.page < self._MAX_PAGES:
                if self.isInterruptionRequested():
                    break  # 面板关闭/刷新时停止继续拉取（避免 API 慢时堆积卡顿）
                params = dict(base_params, page=page)
                headers = {"Authorization": f"Bearer {token}"}
                resp = requests.get(API2_DATA_URL, params=params,
                                    headers=headers, timeout=30)

                # Token 过期 (401)，自动重新登录重试一次
                if resp.status_code == 401:
                    token = self._login()
                    if not token:
                        self.error.emit("接口2 Token 过期且重新登录失败")
                        return
                    headers = {"Authorization": f"Bearer {token}"}
                    resp = requests.get(API2_DATA_URL, params=params,
                                        headers=headers, timeout=30)

                resp.raise_for_status()
                data = resp.json()
                batch = data.get("lists") or []
                if not batch:  # 接口提前返回空页，避免死循环
                    break
                rows.extend(batch)
                # total 可能为字符串，统一转 int；无法解析时按已拉取数量处理
                try:
                    total = int(data.get("total") or 0)
                except (TypeError, ValueError):
                    total = len(rows)
                if page * int(self.pagesize) >= total:
                    break
                page += 1

            self.result_ready.emit(rows)

        except requests.exceptions.Timeout:
            self.error.emit("接口2请求超时（30秒），请检查网络")
        except requests.exceptions.ConnectionError:
            self.error.emit("接口2网络连接失败")
        except Exception as e:
            self.error.emit(f"接口2获取数据失败: {e}")


# ==================== 图像迁移 Worker ====================

def build_image_path(file_path: str, device_code: str, category: str) -> str:
    """拼迁移路径 media/{日期}/{设备码}/{分类目录}/，分类中文按 CATEGORY_DIRS 映射"""
    dir_name = CATEGORY_DIRS.get(category, category)
    return f"media/{file_path}/{device_code}/{dir_name}/"


class MigrateImageWorker(QThread):
    """异步执行图像分类迁移，将图片从一个分类目录移动到另一个分类目录

    按数据源分派（source 参数）：
    - kd（接口2）：JWT 登录 + POST /api/devices/migrate_image/；
    - xqzg（接口1）：Session 登录 + POST /api/snooker_om/migrate_image/，
      需带 Referer + X-CSRFToken（Django CSRF 校验），Session 过期自动重登。
    成功判定：HTTP 200 且响应体 status 不为 "error"
    （xqzg 用 200 + {"status":"error","msg":...} 表达业务失败，只看状态码会假成功）。
    迁移完成后根据成功/失败数量分别触发 success 或 error 信号。

    Signals:
        success(int): 全部迁移成功时触发，参数为成功数量
        error(str): 存在失败或异常时触发，参数为错误描述
        progress(int, int): 每迁移一张触发，参数为(当前序号, 总数)
    """
    success = Signal(int)
    error = Signal(str)
    progress = Signal(int, int)

    def __init__(self, file_path: str, device_code: str,
                 file_names: list, src_category: str, dest_category: str,
                 username=None, password=None, parent=None, source="kd"):
        """file_path 形如 "2026/08/02"；分类传中文（如 "操作"→"待处理"）；
        source: "kd" / "xqzg"（决定端点与认证方式）；
        账号密码缺省时按 source 从 settings.json 对应 api1/api2 读取"""
        super().__init__(parent)
        self.file_path = file_path
        self.device_code = device_code
        self.file_names = file_names
        self.src_category = src_category
        self.dest_category = dest_category
        self.source = "xqzg" if source == "xqzg" else "kd"
        # 账号密码：优先用外部传入，兜底按源从 settings.json 配置读取
        creds = _load_api_credentials()
        cred_key = "api1" if self.source == "xqzg" else "api2"
        cred_cfg = creds.get(cred_key, {})
        self.username = username or cred_cfg.get("username", "")
        self.password = password or cred_cfg.get("password", "")
        self._token = None     # kd：JWT token，登录后赋值
        self._session = None   # xqzg：requests.Session，登录后赋值

    def _login(self):
        """按数据源登录：kd 返回 JWT token；xqzg 返回 Session；失败返回 None"""
        try:
            if self.source == "xqzg":
                session = requests.Session()
                resp = session.post(API1_LOGIN_URL, json={
                    "username": self.username,
                    "password": self.password,
                }, timeout=15)
                if resp.status_code == 200:
                    # CSRF token 绑在 Session 的 cookie 上，必须留住同一个 Session，
                    # 否则后续 POST 会因 token 对不上被 403。
                    self._session = session
                    return session
                return None
            resp = requests.post(API2_LOGIN_URL, json={
                "username": self.username,
                "password": self.password,
            }, timeout=15)
            if resp.status_code == 200:
                # 接口返回格式: {"access": "eyJhbGciOi..."}
                self._token = resp.json().get("access")
                return self._token
        except requests.exceptions.RequestException:
            pass  # 网络异常静默处理，由调用方判断并提示
        return None

    def _post_migrate(self, file_name: str, src_path: str, dest_path: str):
        """按源发起一次迁移 POST，返回 (resp, status_code)；网络异常返回 (None, 0)"""
        # 接口要求 multipart/form-data 格式提交路径参数；(None, 值) 是 requests
        # 表达「只传字段值、不带文件名」的写法，服务端按普通表单字段读取。
        form_data = {
            "src_path": (None, src_path),
            "dest_path": (None, dest_path),
            "file_name": (None, file_name),
        }
        try:
            if self.source == "xqzg":
                # Django CSRF：HTTPS 下校验 Referer；POST 需带 X-CSRFToken
                headers = {
                    "Referer": f"{API1_BASE}/",
                    "X-CSRFToken":
                        (self._session.cookies.get("csrftoken") or "")
                        if self._session else "",
                }
                resp = self._session.post(API1_MIGRATE_URL, files=form_data,
                                          headers=headers, timeout=20)
            else:
                resp = requests.post(API2_MIGRATE_URL, files=form_data,
                                     headers={
                                         "Authorization":
                                             f"Bearer {self._token}"},
                                     timeout=20)
            return resp, resp.status_code
        except requests.exceptions.RequestException:
            return None, 0

    @staticmethod
    def _check_ok(resp) -> tuple:
        """成功判定：HTTP 200 且 body.status != 'error'。返回 (ok, msg)"""
        if resp is None:
            return False, "网络异常"
        if resp.status_code != 200:
            return False, f"HTTP {resp.status_code}: {resp.text[:120]}"
        try:
            data = resp.json()
            if isinstance(data, dict) and data.get("status") == "error":
                return False, str(data.get("msg") or "业务失败")[:160]
        except ValueError:
            pass  # 非 JSON 响应按 HTTP 200 判定成功
        return True, ""

    def _migrate_one(self, file_name: str, src_path: str, dest_path: str) -> tuple:
        """迁移单张图片；认证过期（401/403，含 xqzg Session/CSRF 过期）
        自动重登重试一次。返回 (ok: bool, msg: str)

        只重试一次：重登后仍失败通常意味着权限或路径有问题，反复重试只会拖长
        整体耗时，具体原因交给调用方汇总展示。
        """
        resp, code = self._post_migrate(file_name, src_path, dest_path)
        if resp is not None and code in (401, 403):
            if self._login():
                resp, code = self._post_migrate(file_name, src_path, dest_path)
        return self._check_ok(resp)

    def run(self):
        """线程主入口：登录 → 构造路径 → 逐张迁移 → 汇总结果"""
        try:
            # 前置校验：账号密码必须已配置（按源提示对应接口）
            src_name = "接口1(xqzg)" if self.source == "xqzg" else "接口2(kd)"
            if not self.username or not self.password:
                self.error.emit(f"{src_name}账号密码未配置")
                return

            # 第一步：登录（kd 拿 JWT / xqzg 拿 Session）
            if not self._login():
                self.error.emit(f"{src_name}登录失败，请检查账号密码")
                return

            # 第二步：拼接源路径和目标路径（media/{日期}/{设备码}/{分类}/）
            src_path = build_image_path(self.file_path, self.device_code, self.src_category)
            dest_path = build_image_path(self.file_path, self.device_code, self.dest_category)

            # 第三步：逐张迁移并实时更新进度
            total = len(self.file_names)
            ok_count = 0
            fail_list = []  # 记录失败文件名，方便排查

            for i, fname in enumerate(self.file_names, 1):
                ok, why = self._migrate_one(fname, src_path, dest_path)
                if ok:
                    ok_count += 1
                else:
                    fail_list.append(f"{fname}（{why}）" if why else fname)
                self.progress.emit(i, total)  # 通知 UI 刷新进度条

            # 第四步：汇总结果，全部成功走 success，有失败走 error
            if fail_list:
                # 只列前 5 个失败文件：一次迁移几十张时全量拼进弹窗会把界面撑爆
                shown = ', '.join(fail_list[:5])
                suffix = f'（另有 {len(fail_list) - 5} 个文件未列出）' if len(fail_list) > 5 else ''
                self.error.emit(
                    f"迁移完成：成功 {ok_count} 张，失败 {len(fail_list)} 张\n"
                    f"失败文件: {shown}{suffix}")
            else:
                self.success.emit(ok_count)

        except requests.exceptions.Timeout:
            self.error.emit("迁移请求超时，请检查网络")
        except requests.exceptions.SSLError as e:
            host = "xqzg.newbv.cn" if self.source == "xqzg" else "kd.newbv.cn"
            self.error.emit(_ssl_error_msg(e, host))
        except requests.exceptions.ConnectionError:
            self.error.emit("网络连接失败")
        except Exception as e:
            self.error.emit(f"迁移失败: {e}")


# ==================== 健康度重置（xqzg update_health） ====================

API1_UPDATE_HEALTH_URL = f"{API1_BASE}/api/snooker_om/update_health/"


class HealthUpdateWorker(QThread):
    """异步重置设备健康度：POST xqzg /api/snooker_om/update_health/

    逐台把服务端健康度写为 4000（接口默认值，等于「清零」告警）；
    Session + CSRF 认证（与 MigrateImageWorker 的 xqzg 路径一致），
    401/403 自动重登重试一次。

    成功判定：HTTP 200 且响应体 code == 200（业务成功，响应形如
    {"code": 200, "msg": "成功", "data": {...}}）；只看状态码会假成功。

    Signals:
        result_ready(list, list): (成功球桌名列表, 失败列表
            [(球桌名, 失败描述), ...])
        error(str): 账号未配置 / 登录失败等整体错误
    """
    result_ready = Signal(list, list)
    error = Signal(str)

    def __init__(self, pairs, parent=None):
        """pairs: [(name, device_code), ...]，name 为球桌号仅用于失败提示"""
        super().__init__(parent)
        # 统一去空白并转字符串：球桌号来自表格单元格，可能是 None 或纯数字
        self.pairs = [(str(n or "").strip(), str(c or "").strip())
                      for n, c in (pairs or [])]
        creds = _load_api_credentials()
        api1_cfg = creds.get("api1", {})
        self.username = api1_cfg.get("username", "")
        self.password = api1_cfg.get("password", "")

    def _login(self):
        """登录获取 session（与 SnookerOmFetchWorker 同款），失败返回 None"""
        session = requests.Session()
        try:
            resp = session.post(API1_LOGIN_URL, json={
                "username": self.username,
                "password": self.password,
            }, timeout=15)
            if resp.status_code == 200:
                return session
        except requests.exceptions.RequestException:
            pass
        return None

    def _post_update(self, session, device_code) -> tuple:
        """单台 POST update_health，返回 (ok, err)；err='SESSION' 表示需重登"""
        # Django CSRF：HTTPS 下校验 Referer；POST 需带 X-CSRFToken
        headers = {
            "Referer": f"{API1_BASE}/",
            "X-CSRFToken": session.cookies.get("csrftoken") or "",
        }
        try:
            resp = session.post(API1_UPDATE_HEALTH_URL,
                                # 4000 是服务端「健康」初始值，写回即等于把告警计数清零
                                json={"device_code": device_code, "health": 4000},
                                headers=headers, timeout=20)
            if resp.status_code in (401, 403):
                return False, "SESSION"
            if resp.status_code != 200:
                return False, f"HTTP {resp.status_code}"
            data = resp.json()
            if isinstance(data, dict) and data.get("code") == 200:
                return True, ""
            return False, str(data.get("msg") or "接口返回失败")[:160]
        except requests.exceptions.Timeout:
            return False, "请求超时"
        except requests.exceptions.RequestException:
            return False, "网络连接失败"
        except ValueError:
            return False, "响应解析失败"

    def run(self):
        """登录 → 逐台重置 → 汇总 (成功名单, 失败列表)；无设备码直接计失败"""
        try:
            if not self.username or not self.password:
                self.error.emit("接口1账号密码未配置，请在 settings.json 的 api_credentials.api1 中填写")
                return
            session = self._login()
            if session is None:
                self.error.emit("接口1登录失败，请检查账号密码")
                return
            ok_names, fails = [], []
            for name, code in self.pairs:
                if not code:
                    fails.append((name, "无设备码（球桌库未匹配到设备）"))
                    continue
                ok, err = self._post_update(session, code)
                if err == "SESSION":
                    # Session 过期：重登后重试一次；重登失败保留旧 session
                    # 继续后续设备（勿把 session 置 None，否则后续全崩）
                    new_session = self._login()
                    if new_session is None:
                        fails.append((name, "会话过期且重新登录失败"))
                        continue
                    session = new_session
                    ok, err = self._post_update(session, code)
                if ok:
                    ok_names.append(name)
                else:
                    fails.append((name, err or "未知错误"))
            self.result_ready.emit(ok_names, fails)
        except Exception as e:
            self.error.emit(f"重置健康度失败: {e}")


# ==================== ToDesk 开关指令（xqzg value/） ====================

API1_VALUE_URL = f"{API1_BASE}/api/snooker_om/value/"

# value/ 指令约定（datatype=action）：datavalue 20=开启 todesk / 80=关闭
# （30/70=frp、10=更新提醒、90=重启，桌面端目前只用 todesk 一组）
TODESK_ACTION = "action"
TODESK_VALUE_ON = "20"
TODESK_VALUE_OFF = "80"


def parse_value_response(data) -> tuple:
    """解析 value/ 响应，返回 (ok, errtext)

    成功形如 {"code":200,"msg":"提交成功","data":{"errorcode":0,
    "pushStatus":"SENT","pushMessage":"WebSocket 指令已发送"}}——
    errorcode/errortext 嵌在 data 里（2026-09-20 真机实测，顶层无这些键，
    只看顶层会假失败）。失败形如 data.errorcode=-1 + errortext="该设备号没找到"
    （datacode 必须传设备编码，传 todesk_id 即此错）。
    """
    # 网关卡或错误页会返回 HTML/字符串，先挡掉非 dict，避免后面的 .get 抛异常
    if not isinstance(data, dict):
        return False, str(data)[:160]
    payload = data.get("data") if isinstance(data.get("data"), dict) else {}
    # errorcode 兼容嵌套/顶层，值兼容 int 0 与字符串 "0"
    ec = payload.get("errorcode", data.get("errorcode"))
    if ec in (0, "0"):
        return True, ""
    err = (payload.get("errortext") or data.get("errortext")
           or data.get("msg") or "接口返回失败")
    return False, str(err)[:160]


def pick_todesk_status(rows, table_id, device_code=""):
    """从 status/ 返回行中挑出目标设备的 todesk_status 原始值（未命中 None）

    实测 status/ 不支持 table_id=/device_code= 精确参数（恒 total=0），
    但支持 keyword 模糊过滤；先 keyword 缩量再本地精确匹配 table_id，
    兜底按设备编码匹配。返回原始值（True/False/None/字符串），
    归一化由调用方处理。
    """
    tid = str(table_id or "").strip()
    code = str(device_code or "").strip().lower()
    for row in rows or []:
        if tid and str(row.get("table_id") or "").strip() == tid:
            return row.get("todesk_status")
    # table_id 未命中时按设备编码兜底：球桌重编号后旧 table_id 会失配，
    # 而设备编码与物理机绑定，是更稳定的关联键。
    for row in rows or []:
        if code and str(row.get("device_code") or "").strip().lower() == code:
            return row.get("todesk_status")
    return None


class TodeskToggleWorker(QThread):
    """ToDesk 指令 Worker：下发 value/ 指令 → 后台轮询设备上报确认

    全链路：Session 登录 → 补种 csrftoken → form POST value/
    （datacode=设备编码, datatype=action, datavalue=20/80，JSON 会被接口
    忽略必须 data= 提交）→ 服务端 WebSocket 即时推送设备 → 轮询
    GET status/?keyword=<球桌号>（table_id=/device_code= 参数实测无效，
    keyword 有效）核对 todesk_status 是否翻转到期望值。

    ⚠️ 实测（2026-09-20 真机）：to_desk_status 只在设备主动上报时更新，
    指令送达（errorcode=0）后实时行可能长时间不翻转（>5 分钟观测）——
    confirmed 仅代表读到设备上报的目标状态；超时 unconfirmed 不代表指令失败。
    UI 侧在 confirmed 后才把字体置绿，未收到回报保持原字体颜色。

    轮询参数可在配置 todesk_toggle 域覆盖：
    poll_interval（秒，默认 10）/ max_polls（次数，默认 12）。

    Signals:
        sent_ok(): 指令已被服务端受理（errorcode=0），仅表示已下发，不代表设备回报
        confirmed(str): 轮询读到设备上报的目标状态，参数=归一化 todesk_status（'1'/'0'）
        unconfirmed(str): 轮询期内设备未上报新状态（上报有延迟，非指令失败），
            参数=最后一次读到的状态（可能为空）
        error(str): 下发失败 / 登录失败等整体错误
    """
    sent_ok = Signal()
    confirmed = Signal(str)
    unconfirmed = Signal(str)
    error = Signal(str)

    def __init__(self, device_code, table_id, turn_on, parent=None):
        super().__init__(parent)
        self.device_code = str(device_code or "").strip()
        self.table_id = str(table_id or "").strip()
        self.turn_on = bool(turn_on)
        creds = _load_api_credentials()
        api1_cfg = creds.get("api1", {})
        self.username = api1_cfg.get("username", "")
        self.password = api1_cfg.get("password", "")
        # 轮询参数：merged 配置顶层 todesk_toggle 优先，兼容 api_credentials 子键
        toggle_cfg = creds.get("todesk_toggle") or _load_toggle_config()
        try:
            self.poll_interval = max(0.5, float(toggle_cfg.get("poll_interval", 10)))
        except (TypeError, ValueError):
            self.poll_interval = 10.0
        try:
            self.max_polls = max(1, int(toggle_cfg.get("max_polls", 12)))
        except (TypeError, ValueError):
            self.max_polls = 12

    @staticmethod
    def _norm_status(v) -> str:
        """接口返回的 todesk_status 归一化：bool→'1'/'0'，其余转字符串。

        与 table_db._norm_todesk_status 同口径（Worker 线程不 import
        table_db，避免拉起数据库连接；两处规则需保持同步）。"""
        if isinstance(v, bool):
            return "1" if v else "0"
        s = str(v if v is not None else "").strip()
        if s in ("1", "true", "True"):
            return "1"
        if s in ("0", "false", "False"):
            return "0"
        return s

    def _login(self):
        """登录获取 session（与 SnookerOmFetchWorker 同款），失败返回 None"""
        session = requests.Session()
        try:
            resp = session.post(API1_LOGIN_URL, json={
                "username": self.username,
                "password": self.password,
            }, timeout=15)
            if resp.status_code == 200:
                return session
        except requests.exceptions.RequestException:
            pass
        return None

    @staticmethod
    def _ensure_csrf(session):
        """确保 session 带 csrftoken cookie（登录后一般已种；无则 GET 首页补种）"""
        if session.cookies.get("csrftoken"):
            return
        # 登录接口本身不保证下发 csrftoken；GET 一次首页让 Django 中间件补种，
        # 否则后续 POST 会被 CSRF 校验直接 403。
        try:
            session.get(f"{API1_BASE}/", timeout=15)
        except requests.exceptions.RequestException:
            pass

    def _post_value(self, session) -> tuple:
        """form POST 一次开关指令，返回 (ok, err)；err='SESSION' 表示需重登"""
        headers = {
            "Referer": f"{API1_BASE}/",
            "X-CSRFToken": session.cookies.get("csrftoken") or "",
        }
        try:
            resp = session.post(
                API1_VALUE_URL,
                # 必须用 data= 走 form 编码；json= 会被接口当成空表单忽略（实测），
                # 表现是指令永远发不出去但 HTTP 仍返回 200。
                data={
                    "datacode": self.device_code,
                    "datatype": TODESK_ACTION,
                    "datavalue": (TODESK_VALUE_ON if self.turn_on
                                  else TODESK_VALUE_OFF),
                },
                headers=headers, timeout=20)
            if resp.status_code in (401, 403):
                return False, "SESSION"
            if resp.status_code != 200:
                return False, f"HTTP {resp.status_code}: {resp.text[:120]}"
            # 成功/失败判定走 parse_value_response（errorcode 嵌在 data 里，
            # 失败时 errortext 给出原因如「该设备号没找到」）
            return parse_value_response(resp.json())
        except requests.exceptions.Timeout:
            return False, "请求超时"
        except requests.exceptions.RequestException:
            return False, "网络连接失败"
        except ValueError:
            return False, "响应解析失败"

    def _read_live_status(self, session) -> str:
        """GET status/?keyword=<球桌号> 读该设备实时 todesk_status（归一化）

        实测 table_id=/device_code= 精确参数无效（恒 total=0），
        keyword 模糊过滤有效；keyword 缩量后本地精确匹配 table_id。
        """
        # 只取前 20 条：keyword 已把候选缩到目标附近，取太多纯属浪费带宽
        params = {"page": 1, "pagesize": 20,
                  "keyword": self.table_id or self.device_code}
        resp = session.get(API1_DATA_URL, params=params, timeout=20)
        resp.raise_for_status()
        rows = resp.json().get("results") or []
        raw = pick_todesk_status(rows, self.table_id, self.device_code)
        return self._norm_status(raw)

    def run(self):
        """下发 → 轮询确认主流程（Session 过期自动重登重试一次）"""
        try:
            if not self.device_code:
                self.error.emit("该球桌无设备编码，无法下发指令")
                return
            if not self.username or not self.password:
                self.error.emit("接口1账号密码未配置，请在 settings.json 的 api_credentials.api1 中填写")
                return
            session = self._login()
            if session is None:
                self.error.emit("接口1登录失败，请检查账号密码")
                return
            self._ensure_csrf(session)

            ok, err = self._post_value(session)
            if err == "SESSION":
                session = self._login()
                if session is None:
                    self.error.emit("会话过期且重新登录失败")
                    return
                self._ensure_csrf(session)
                ok, err = self._post_value(session)
            if not ok:
                self.error.emit(f"指令下发失败: {err or '未知错误'}")
                return
            self.sent_ok.emit()

            expect = "1" if self.turn_on else "0"
            last = ""
            for _ in range(self.max_polls):
                # 按小步进 sleep 便于及时响应打断（面板关闭不悬挂线程）
                for _ in range(max(1, int(self.poll_interval / 0.2))):
                    if self.isInterruptionRequested():
                        return
                    QThread.msleep(200)
                try:
                    last = self._read_live_status(session)
                except (requests.exceptions.RequestException, ValueError):
                    continue  # 单次读状态失败不终止轮询，等下一轮
                # 状态没翻转就继续轮询：设备上报有延迟，读到旧值不代表指令失败
                if last == expect:
                    self.confirmed.emit(last)
                    return
            self.unconfirmed.emit(last)
        except Exception as e:
            self.error.emit(f"ToDesk 开关执行失败: {e}")


# ==================== 登录测试（管理设置页「测试连接」用） ====================

class LoginTestWorker(QThread):
    """测试 API 登录是否成功

    Signals:
        success(str): 成功提示
        error(str): 失败原因
    """
    success = Signal(str)
    error = Signal(str)

    def __init__(self, api_name, username=None, password=None, parent=None):
        """api_name: "api1"（xqzg Session）或 "api2"（kd JWT）"""
        super().__init__(parent)
        self.api_name = api_name
        creds = _load_api_credentials()
        cfg = creds.get(api_name, {})
        self.username = username or cfg.get("username", "")
        self.password = password or cfg.get("password", "")

    def run(self):
        """按 api_name 走对应登录接口，仅验证认证是否通过"""
        if not self.username or not self.password:
            self.error.emit("账号或密码为空，请先填写")
            return
        try:
            if self.api_name == "api1":
                session = requests.Session()
                resp = session.post(API1_LOGIN_URL, json={
                    "username": self.username, "password": self.password}, timeout=15)
                ok = resp.status_code == 200
            else:
                resp = requests.post(API2_LOGIN_URL, json={
                    "username": self.username, "password": self.password}, timeout=15)
                # kd 的 200 也可能带空 access，必须校验 token 才说明认证真的通过
                ok = resp.status_code == 200 and bool(resp.json().get("access"))
            if ok:
                self.success.emit("账号密码验证通过")
            else:
                self.error.emit(f"登录失败（HTTP {resp.status_code}），请检查账号密码")
        except requests.exceptions.Timeout:
            self.error.emit("连接超时（15秒），请检查网络")
        except requests.exceptions.SSLError as e:
            host = "xqzg.newbv.cn" if self.api_name == "api1" else "kd.newbv.cn"
            self.error.emit(_ssl_error_msg(e, host))
        except requests.exceptions.ConnectionError:
            self.error.emit("网络连接失败，请检查网络")
        except Exception as e:
            self.error.emit(f"测试失败: {e}")
