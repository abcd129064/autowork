"""只读租赁账单，按用户选中的账期返回完整快照。"""
from base64 import b64decode, urlsafe_b64decode
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
import json
from math import isfinite
import re
from threading import Event, local
from time import time
from urllib.parse import urlsplit

import requests
from PySide6.QtCore import QObject, QRunnable, Signal

from core.payment_ledger import Bill, CUTOVER, is_test_bill, month_key, period_of, sync_months, text
from workers.table_worker import API1_BASE, BASE_URL as LISTEXT_URL, DEFAULT_HEADERS

VALID_METHODS = ("WX_PAY", "MANUAL", "ALI_PAY")
DEFAULT_LEASE_SECONDS = 10 * 60


def merge_channel(*values):
    parts = {p for v in values for p in text(v).split("+") if p}
    return "+".join(sorted(parts))


def _channel_set(data):
    rows = data.get("rows") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        return set()
    return {text(r.get("paymentMethod")) for r in rows
            if isinstance(r, dict) and text(r.get("paymentState")) == "PAY_SUCCESS"
            and text(r.get("paymentMethod")) in VALID_METHODS}


LISTEXT_FIXED_PARAMS = {
    "roomName": "", "roomInfo": "", "roomStatus": "", "calculated": "", "sales": "", "code": "",
    "name": "", "deviceVersion": "", "tableType": "", "contractStatus": "", "feeStatus": "",
    "startTime": "", "endTime": "", "billingStartDate": "", "billingEndDate": "",
    "contractEndStartDate": "", "contractEndEndDate": "", "startLastPlay": "", "endLastPlay": "",
    "status": "", "unlinedays": "", "nomatchdays": "", "onlineStatus": "",
}
_ROSTER_FIELDS = ("id", "name", "roomName", "roomCode", "sales", "tableType", "status",
                  "createTime", "cancelOrderDate")


def _anonymous_request(request):
    # listext 使用独立的公开接口。requests 合并会话和本机认证信息后，再移除租赁凭据。
    request.headers.pop("Authorization", None)
    request.headers.pop("Cookie", None)
    return request


def _listext_rows(get, cancelled):
    """按返回的实际行数取全球桌，再分别生成收款名单和退单日期。"""
    rows, total = [], None
    seen = set()
    for page in range(1, 51):
        if cancelled():
            raise InterruptedError
        params = {"pageNo": page, "pageSize": 1000, **LISTEXT_FIXED_PARAMS}
        resp = get(LISTEXT_URL, params=params, headers=DEFAULT_HEADERS, auth=_anonymous_request,
                   timeout=(5, 15), allow_redirects=False)
        if cancelled():
            raise InterruptedError
        body = resp.json() if resp.status_code == 200 else {}
        inner = body.get("data") if isinstance(body, dict) else None
        if not isinstance(inner, dict) or text(body.get("code")) != "200":
            raise ValueError("球桌清单获取失败。")

        # 服务端可能限制每页行数。缺少编号的旧数据只能按球房和桌号检查退单日期是否重复。
        batch = inner.get("lists")
        count = text(inner.get("count", inner.get("total")))
        if not isinstance(batch, list) or not count.isdecimal() or total not in (None, int(count)):
            break
        total = int(count)
        for item in batch:
            if not isinstance(item, dict):
                raise ValueError("球桌记录格式不正确。")
            row = {k: text(item.get(k)) for k in _ROSTER_FIELDS}
            row["code"] = text(item.get("code"))
            if text(item.get("feeStatus")):
                row["feeStatus"] = text(item["feeStatus"])
            key = row["id"] or (row["roomCode"], row["roomName"], row["name"])
            if key in seen:
                raise ValueError("球桌列表重复。")
            seen.add(key)
            rows.append(row)
        if len(rows) == total:
            return rows
        if not batch or len(rows) > total:
            break
    raise ValueError("球桌清单未取全。")


def _validated_roster(rows):
    """沿用球桌管理的编号校验与测试球房名单，保留手动版本和退单设备。"""
    from database.device_keys import device_uid_for
    from database.table_db import TEST_ROOM_NAMES, validate_table_snapshot

    # 先校验全量，不能让排除测试球房掩盖重复或缺失的设备编号。
    validate_table_snapshot(rows)
    roster = [row for row in rows if row["roomName"] not in TEST_ROOM_NAMES]
    if not roster:
        raise ValueError("球桌清单没有可用记录，保留原数据。")
    # 两个不同的桌号也可能共用同一台设备。只保存重复组的首个清单 ID，设备编码不写入收款台账。
    first = {}
    for row in roster:
        uid = device_uid_for(row.pop("code", None))
        if uid and row["status"] == "0":
            original = first.setdefault(uid, row)
            if original is not row:
                original["duplicate_group"] = row["duplicate_group"] = original["id"]
    return roster


def fetch_roster(cancelled):
    """单独刷新完整球桌名单，无需登录租赁后台。"""
    return _validated_roster(_listext_rows(requests.get, cancelled))


def service_url():
    """与运维共用 HTTPS 域名，租赁后台使用独立的认证路径。"""
    return API1_BASE.rstrip("/") + "/xqzs/prod-api"


class _LeaseAccessError(ValueError):
    """租赁接口拒绝访问时，不能用缺省字段覆盖原快照。"""


class LeaseExpiredError(_LeaseAccessError):
    """只有 401 允许重新登录，403 保留权限错误。"""


def _check_access(code):
    if code == "401":
        raise LeaseExpiredError("登录已失效，请重新登录。")
    if code == "403":
        raise _LeaseAccessError("当前账号没有账单权限，保留原数据。")


def _body(response):
    _check_access(str(response.status_code))
    if not 200 <= response.status_code < 300:
        raise ValueError(f"收款接口返回 HTTP {response.status_code}，保留原数据。")
    try:
        body = response.json()
    except ValueError:
        raise ValueError("收款接口未返回 JSON。") from None
    if not isinstance(body, dict):
        raise ValueError("收款接口响应格式不正确。")
    _check_access(text(body.get("code")))
    if text(body.get("code")) != "200":
        raise ValueError("收款接口未返回成功状态，保留原数据。")
    return body


def captcha():
    body = _body(requests.get(service_url() + "/captchaImage", timeout=(5, 10),
                              allow_redirects=False))
    if body.get("captchaEnabled") is False:
        return "", b""
    if not body.get("uuid") or not body.get("img"):
        raise ValueError("未收到验证码，请重新获取。")
    return body["uuid"], b64decode(body["img"], validate=True)


@dataclass(frozen=True, repr=False)
class LeaseGrant:
    """收款后台签发的令牌和到期时间，只在内存中传递。"""

    token: str
    expires_at: float


def _lease_expiry(body, token, now):
    # 后台可能只返回不透明令牌。没有期限时按十分钟锁定，有多个期限时取最早的一项。
    deadlines = []
    for key in ("expires_in", "expiresIn", "expireTime", "expiresAt", "expires_at", "exp"):
        value = body.get(key)
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            continue
        try:
            seconds = float(value)
        except (ValueError, OverflowError):
            continue
        if not isfinite(seconds):
            continue
        if key in ("expires_in", "expiresIn"):
            deadlines.append(now + seconds)
        else:
            deadlines.append(seconds / 1000 if seconds >= 10**12 else seconds)

    # 只用登录响应中 JWT 的 exp 限制显示时间，不能凭本地解码通过登录。
    parts = token.split(".")
    if len(parts) == 3:
        try:
            claims = json.loads(urlsafe_b64decode(parts[1] + "==="))
            exp = float(claims["exp"])
            if isfinite(exp):
                deadlines.append(exp)
        except (ValueError, KeyError, TypeError, OverflowError):
            pass
    return min(deadlines, default=now + DEFAULT_LEASE_SECONDS)


def login(session, credentials, *, with_expiry=False):
    try:
        body = _body(session.post(service_url() + "/login", json=credentials,
                                  timeout=(5, 15), allow_redirects=False))
    except ValueError:
        raise ValueError("登录失败，请检查账号、密码及验证码。") from None
    token = body.get("token")
    if not isinstance(token, str) or not token.strip():
        raise ValueError("后台没有返回登录令牌。")
    token = _lease_token(token)
    if not with_expiry:
        return token
    now = time()
    expires_at = _lease_expiry(body, token, now)
    if expires_at <= now:
        raise ValueError("登录已失效，请重新登录。")
    return LeaseGrant(token, expires_at)


def _lease_token(token):
    token = re.sub(r"(?i)^Bearer\s+", "", token.strip()).strip()
    if not token or not token.isascii() or any(c.isspace() for c in token):
        raise ValueError("请填写有效的租赁后台令牌。")
    return token


def authenticate(credentials, *, with_expiry=False):
    """只向收款后台提交登录字段，登录会话不复用于其他接口。"""
    with requests.Session() as session:
        return login(session, credentials, with_expiry=with_expiry)


class LeaseClient:
    def __init__(self, base, token, session, cancelled, *, cache_reads=False):
        origin = urlsplit(base)
        if (origin.scheme != "https" or not origin.hostname or origin.username or
                origin.password or origin.query or origin.fragment):
            raise ValueError("租赁接口需使用有效的 HTTPS 服务地址。")
        token = _lease_token(token)
        self.api_base = base.rstrip("/") + "/system/"
        self.base = self.api_base + "leaseOrder/"
        self.session = session
        self.headers = {**DEFAULT_HEADERS, "Authorization": "Bearer " + token}
        self.cancelled = cancelled
        self._cmap_cache = None
        self._responses = {} if cache_reads else None
        self.related_bills: dict[str, list[Bill]] = {}

    def get(self, route, **params):
        return self._get_url(self.base + route, **params)

    def _get_url(self, url, **params):
        if self.cancelled():
            raise InterruptedError
        # 一次同步中，跨月订单的明细、流水和全量列表只读一次。不同月份的主表参数不同。
        key = url, tuple(params.items())
        if self._responses is not None and key in self._responses:
            return self._responses[key]
        response = self.session.get(url, headers=self.headers, params=params,
                                    timeout=(5, 15), allow_redirects=False)
        body = _body(response)
        if self._responses is not None:
            self._responses[key] = body
        return body

    def _paged(self, url, label, **extra):
        """列表分页按 total 校验取全，防部分页覆盖旧快照；label 用「订单」「月度账单」等。"""
        seen = set()
        out = []
        total = None
        for page in range(1, 51):
            body = self._get_url(url, pageNum=page, pageSize=1000, **extra)
            data = body.get("data")
            source = data if isinstance(data, dict) else body
            rows = source.get("rows", source.get("lists", data))
            count = source.get("total", body.get("total"))
            if not isinstance(rows, list) or not text(count).isdigit():
                raise ValueError(f"{label}列表缺少行或总数，未更新。")
            if total is not None and total != int(count):
                raise ValueError(f"分页期间{label}总数发生变化，请重新同步。")
            total = int(count)
            for row in rows:
                key = text(row.get("id")) if isinstance(row, dict) else ""
                if not key.isdigit() or key in seen:
                    raise ValueError(f"{label}编号缺失或分页重复，未更新。")
                seen.add(key)
                out.append(row)
            if len(seen) == total:
                return out
            if not rows or len(seen) > total:
                break
        raise ValueError(f"{label}列表未取全，保留原数据。")

    def orders(self):
        """leaseOrder 列表不支持按月筛选，全量拉取后本地预筛。"""
        return self._paged(self.base + "list", "订单")

    @staticmethod
    def _in_scope(order, month, *, include_unknown=True):
        # 月份不明的订单仍须查明细，但不能仅凭此认定为本月的跨月结算。
        for part in re.split(r"[,，、]", text(order.get("months"))):
            match = re.fullmatch(r"([1-9]\d{3})[-/]?(0?[1-9]|1[0-2])", part.strip())
            if match and month_key(*match.groups()) == month:
                return True
            if not match and include_unknown:
                return True
        return False

    @staticmethod
    def _contract_data(result, cid):
        # 已删除的合同可能只返回成功状态，缺档时仍可从账单和订单补齐归属。
        data = result.get("data")
        if not isinstance(data, dict) or not data:
            return None

        # 单查结果可省略 ID。明确返回了其他合同的 ID 时，两边都不能用这份详情。
        returned_id = text(data.get("id"))
        return data if not returned_id or returned_id == text(cid) else None

    def _contract_map(self, month_bills):
        """contractId -> 合同记录（提供 contractNo、clubName）；列表缺档的合同逐个单查兜底。"""
        # 相邻月份补查到的子合同也要交给最后一次设备匹配。
        cmap = self._cmap_cache if self._responses is not None else None
        if cmap is None:
            cmap = {text(row["id"]): row for row in self._paged(self.api_base + "contract/list", "合同")}
        extra_ids = []
        for item in month_bills:
            cid = text(item.get("contractId"))
            if cid and cid not in cmap and cid not in extra_ids:
                extra_ids.append(cid)
        for cid in extra_ids:
            if self.cancelled():
                raise InterruptedError
            result = self._get_url(self.api_base + "contract/" + cid)
            data = self._contract_data(result, cid)
            if data is not None:
                cmap[cid] = data
        self._cmap_cache = cmap
        return cmap

    def _contract_details(self, cids):
        """并发单查不在主合同列表里的子合同/加桌合同详情（Session 复用避免重复握手）。"""
        tls = local()

        def session_for_worker():
            if not hasattr(tls, "session"):
                s = requests.Session()
                s.headers.update(self.headers)
                tls.session = s
            return tls.session

        def one(cid):
            if self.cancelled():
                raise InterruptedError
            resp = session_for_worker().get(self.api_base + "contract/" + str(cid),
                                           timeout=(5, 15), allow_redirects=False)
            return cid, self._contract_data(_body(resp), cid)

        out = {}
        with ThreadPoolExecutor(max_workers=12) as pool:
            for cid, data in pool.map(one, list(cids)):
                if data is not None:
                    out[cid] = data
        return out

    @staticmethod
    def _contract_fields(record, *, trial=False):
        # 保留旧快照的固定列。新增字段只保存明确的值，收费数为零也要保留。
        fixed = ("contractNo", "clubName", "startTime")
        counts = ("contractState", "equipmentNum", "payNum")
        optional = ("endTime", "delFlag")
        if trial:
            optional += counts
        else:
            fixed += counts
        fields = {key: text(record.get(key)) for key in fixed}
        fields.update({key: value for key in optional if (value := text(record.get(key)))})
        return fields

    def table_meta(self):
        """同步租赁设备、正式和试用合同，以及球桌清单和退单日期。"""
        eq_rows = [e for e in self._paged(self.api_base + "equipment/list", "设备")
                   if text(e.get("delFlag")) != "2"]
        # 试用合同到期后仍要核对绑定。两个列表的 ID 分开保存，避免同号覆盖正式合同。
        trials = {text(c["id"]): self._contract_fields(c, trial=True)
                  for c in self._paged(self.api_base + "trialContract/list", "试用合同")
                  if text(c.get("delFlag")) != "2" and text(c.get("contractNo"))}
        cmap = dict(self._cmap_cache or self._contract_map([]))
        missing_cids = []
        for e in eq_rows:
            cid = text(e.get("contractId"))
            if cid and cid not in cmap and cid not in missing_cids:
                missing_cids.append(cid)
        if missing_cids and not self.cancelled():
            cmap.update(self._contract_details(missing_cids))

        contracts = {}
        for cid, c in cmap.items():
            if not isinstance(c, dict):
                continue
            contracts[str(cid)] = self._contract_fields(c)

        try:
            rows = _listext_rows(self.session.get, self.cancelled)
            warning = ""
        except (ValueError, requests.RequestException):
            # 退单信息来自独立接口，失败时仍可显示账单和设备信息。
            rows = []
            warning = "退单日期暂不可用。"

        # 旧接口可能提供退单日期却不返回设备编号。这些日期仍可展示，但不能更新整份名单。
        cancels = [{k: row[k] for k in ("name", "roomName", "roomCode", "cancelOrderDate")}
                   for row in rows if row["cancelOrderDate"]]
        try:
            roster = _validated_roster(rows)
        except ValueError:
            roster = []

        return {
            "equipments": [{"id": e.get("id"), "tableNo": text(e.get("tableNo")),
                            "clubName": text(e.get("clubName")), "contractId": e.get("contractId"),
                            "contractNo": text(e.get("contractNo")), "installTime": text(e.get("installTime")),
                            **{k: text(e[k]) for k in ("trialContractId", "trialContractNo") if text(e.get(k))},
                            "createTime": text(e.get("createTime"))} for e in eq_rows if text(e.get("tableNo"))],
            "contracts": contracts,
            "trial_contracts": trials,
            "roster": roster,
            "cancel_dates": cancels,
            "warning": warning,
            "updated": datetime.now().strftime("%Y-%m-%d %H:%M"),
        }

    @staticmethod
    def _trial_flag(raw):
        return {"true": True, "false": False, "0": False, "1": True}.get(text(raw).lower())

    @classmethod
    def _bill_issue(cls, main, sources, *, check_identity=True, attempts=()):
        """核对主表和各笔订单中的同一账单，保留冲突字段和来源。"""
        if not sources:
            return ""

        def facts(item):
            # 金额按数值比较，接口返回的 350、350.0 和 "350.00" 属于同一金额。
            amount = text(item.get("payableAmount"))
            if amount:
                try:
                    number = Decimal(amount)
                    if number.is_finite():
                        amount = number
                except InvalidOperation:
                    pass
            values = {"设备数": text(item.get("equipmentNum")), "支付状态": text(item.get("paymentState")),
                      "试用标记": cls._trial_flag(item.get("isTrial")), "减免后金额": amount,
                      "收费设备数": text(item.get("payNum"))}
            if check_identity:
                values.update({"合同 ID": text(item.get("contractId")), "合同号": text(item.get("contractNo")),
                               "球房": text(item.get("clubName")), "桌号": text(item.get("tableNo")).upper()})
            return values

        # 明细逐字段保留首个明确值。主表不完整时，后续订单之间仍要核对。
        known, notes = {}, {}
        monthly = facts(main)
        for item, oid in sources:
            for label, value in facts(item).items():
                if label == "支付状态" and oid in attempts:
                    continue
                # 跨月补缴和退款沿用原校验，订单之间连缺值也须一致。
                if check_identity and value in (None, ""):
                    continue
                if label not in known:
                    known[label] = value, oid
                    prior = monthly[label]
                    if prior in (None, "") or value in (None, ""):
                        continue
                    origin = f"月度账单主表与订单 {oid}"
                else:
                    prior, first = known[label]
                    origin = f"订单 {first} 与 {oid}"
                if prior != value:
                    left = "空" if prior in (None, "") else prior
                    right = "空" if value in (None, "") else value
                    notes.setdefault(origin, []).append(f"{label} {left} / {right}")
        return "；".join(f"{origin} 返回值不一致（{'；'.join(diffs)}）" for origin, diffs in notes.items())

    @classmethod
    def _monthly_issue(cls, main, sources, orders, state, channel):
        # 同一账单可以多次发起支付。按非删除订单的 ID 判重，支付渠道和流水条数不能代替订单状态。
        states = {oid: text(order.get("paymentState")) for oid, order in orders.items()
                  if text(order.get("delFlag")) != "2"}
        successes = [oid for oid, value in states.items() if value == "PAY_SUCCESS"]
        attempts = {oid for oid, value in states.items() if value in ("WAIT_PAY", "PAY_FAIL", "PAY_FAILED")}
        active = [(item, oid) for item, oid in sources if oid in states]
        issue = cls._bill_issue(main, active, attempts=attempts if successes else ())
        payment = ""
        if len(successes) > 1:
            payment = f"同一账单关联多笔支付成功的订单 {'、'.join(successes)}，请核对是否重复收款"
        elif state == "0" and successes:
            payment = f"账单未付，关联订单 {successes[0]} 已支付"
        elif state == "1" and attempts and len(attempts) == len(states) and not channel:
            payment = f"账单已付，关联订单 {'、'.join(states)} 均未支付成功"
        return "；".join(filter(None, (issue, payment)))

    def fetch(self, month, progress):
        self.related_bills = {}
        if month < CUTOVER or month_key(*month.split("-")) != month:
            raise ValueError("历史月份不请求接口。")
        year, mon = int(month[:4]), int(month[5:7])
        # 月度主表包含未生成订单的续租账单。跨月订单里的其他账期只作补缴或预付证据。
        main_rows = self._paged(self.api_base + "contractInfo/list", "月度账单", year=year, month=mon)
        deleted = {text(item["id"]) for item in main_rows if text(item.get("delFlag")) == "2"}
        month_bills = [item for item in main_rows if text(item["id"]) not in deleted and period_of(item) == month]
        if not month_bills:
            return []
        cmap = self._contract_map(month_bills)
        orders = self.orders()
        omap = {text(o["id"]): o for o in orders}

        base_by_id = {}
        linked_orders = {}  # bid -> 保序去重的来源订单号列表（leaseOrderId 优先）
        for b in month_bills:
            key = text(b["id"])
            base_by_id[key] = b
            oid = text(b.get("leaseOrderId"))
            if oid:
                linked_orders.setdefault(key, [])
                if oid not in linked_orders[key]:
                    linked_orders[key].append(oid)

        wanted_order_ids = {oid for oids in linked_orders.values() for oid in oids}
        scan_orders = [o for o in orders if self._in_scope(o, month) or text(o["id"]) in wanted_order_ids]

        progress(0, max(1, len(scan_orders)))
        entries_by_bill = {}
        related_sources = {}
        for index, order in enumerate(scan_orders, 1):
            if self.cancelled():
                raise InterruptedError
            order_id = text(order["id"])
            entries = self.get("contractInfoList/" + order_id).get("data")
            if not isinstance(entries, list):
                raise ValueError("月度账单响应不完整，未更新。")
            # months 为空的订单也会被扫描。必须有选中账期的关联依据，才能采纳其余月份。
            linked = order_id in wanted_order_ids or self._in_scope(order, month, include_unknown=False)
            other = []
            for item in entries:
                if not isinstance(item, dict):
                    raise ValueError("无法识别月度账单。")
                key = text(item.get("id"))
                # 旧订单仍可能带出已删除的月账单，主表的删除标记优先。
                if key in deleted:
                    continue
                removed = text(item.get("delFlag")) == "2"
                try:
                    period = period_of(item)
                except ValueError:
                    if key in base_by_id and not removed:
                        raise
                    continue
                if period != month:
                    # 跨月不从起始日推断账期，缺少独立账单 ID 的记录也不能改动旧账。
                    if (key.isdecimal() and int(key) > 0 and re.fullmatch(r"[1-9][0-9]{3}", text(item.get("year")))
                            and re.fullmatch(r"[0-9]{1,2}", text(item.get("month")))):
                        other.append(((period, key), item))
                    continue
                if removed:
                    continue
                linked = True
                if not key:
                    raise ValueError("账单缺失系统编号，未更新。")
                base_by_id.setdefault(key, item)
                linked_orders.setdefault(key, [])
                if order_id not in linked_orders[key]:
                    linked_orders[key].append(order_id)
                entries_by_bill.setdefault(key, []).append((item, order_id))
            if linked:
                for identity, item in other:
                    related_sources.setdefault(identity, []).append((item, order_id))
            progress(index, max(1, len(scan_orders)))

        records_cache = {}

        def methods_for(oids, *, cached_only=False):
            chans = set()
            for oid in oids:
                if oid not in records_cache:
                    if self.cancelled():
                        raise InterruptedError
                    # 同一账单可能先后发起多次支付。待支付、失败订单选过的渠道不能当成实付渠道。
                    order = omap.get(oid, {})
                    method = text(order.get("paymentMethod"))
                    can_fallback = text(order.get("paymentState")) in ("", "PAY_SUCCESS")
                    if cached_only:
                        if can_fallback and method in VALID_METHODS:
                            chans.add(method)
                        continue
                    try:
                        found = _channel_set(self.get("paymentRecords/" + oid).get("data"))
                    except _LeaseAccessError:
                        raise
                    except (ValueError, requests.RequestException):
                        found = set()
                    if not found and can_fallback and method in VALID_METHODS:
                        found.add(method)
                    records_cache[oid] = found
                chans |= records_cache[oid]
            return "+".join(sorted(chans))

        details_cache = {}

        def order_detail(order_id):
            # 个别未付款账单的 leaseOrderId 指向已删除或异常订单；单查详情只作兜底，
            # 查不到不能拖垮整月账单（登录失效除外，必须立即中断）。
            if order_id not in details_cache:
                try:
                    data = self.get(order_id).get("data")
                except _LeaseAccessError:
                    raise
                except (ValueError, requests.RequestException):
                    data = None
                details_cache[order_id] = data if isinstance(data, dict) and text(data.get("id")) == order_id else {}
            return details_cache[order_id]

        def build_bill(key, item0, sources, oids, *, related=False):
            cinfo = cmap.get(text(item0.get("contractId")), {})
            first_oid = oids[0] if oids else ""
            order0 = omap.get(first_oid, {})

            refund = any(omap.get(oid, {}).get(field) in ("REFUNDING", "REFUNDED")
                         for oid in oids for field in ("paymentState", "orderState"))
            # 主表只给合同 ID 时先按档案补合同号，避免用同一笔订单同时补号和验证归属。
            if not (related or refund) and not text(item0.get("contractNo")) and text(cinfo.get("contractNo")):
                item0 = {**item0, "contractNo": cinfo["contractNo"]}

            def bill_field(field):
                return text(item0.get(field)) or next(
                    (text(it.get(field)) for it, _ in sources if text(it.get(field))), "")

            # 主合同优先，字段补齐就停止查询。其他订单只用于补归属，金额和编号跟随同一个订单 ID。
            contract = bill_field("contractNo") or text(cinfo.get("contractNo"))
            club = bill_field("clubName") or text(cinfo.get("clubName")) or text(order0.get("clubName"))
            no = bill_field("tableNo") or text(cinfo.get("tableNo"))
            for oid in oids:
                if contract and club:
                    break
                candidate = details_cache.get(oid, {}) if related else order_detail(oid)
                contract = contract or text(candidate.get("contractNo")) or text(omap.get(oid, {}).get("contractNo"))
                if not contract:
                    nos = {text(n) for n in candidate.get("contractNoList") or [] if text(n)}
                    if len(nos) == 1:
                        contract = next(iter(nos))
                club = club or text(candidate.get("clubName")) or text(omap.get(oid, {}).get("clubName"))
            detail = details_cache.get(first_oid, {})
            no = no or text(detail.get("tableNo")) or text(order0.get("tableNo"))

            # 先用解析出的合同号与球房名剔除测试单，避免测试合同进冲突或触发流水查询。
            state = bill_field("paymentState")
            probe = Bill(key, contract, club, no, 0, state, None, "", first_oid)
            if is_test_bill(probe):
                return None
            # 失效合同可能继续生成未付账单。保留实际已付记录，合同失效不代表这笔款已退。
            if not related and text(cinfo.get("contractState")) == "EXPIRED" and state != "1":
                return None
            if not contract and not club and not related:
                return None

            count_raw = bill_field("equipmentNum")
            pay_raw = bill_field("payNum")
            c_count = text(cinfo.get("equipmentNum"))
            count = (int(count_raw) if count_raw.isdigit()
                     else (int(c_count) if c_count.isdigit() else 0))
            trial = self._trial_flag(item0.get("isTrial"))
            if trial is None and sources:
                trial = self._trial_flag(sources[0][0].get("isTrial"))
            # 月度主表常缺减免后金额，优先取订单里的同月账单明细。原值缺失时只给旧的应付金额补值。
            bill_payable = next((text(it.get("payableAmount")) for it, _ in sources
                                 if text(it.get("payableAmount"))), text(item0.get("payableAmount")))
            payable = bill_payable or text(item0.get("price"))

            channel = methods_for(oids, cached_only=related) if state == "1" else ""
            if related or refund:
                issue = self._bill_issue(item0, sources, check_identity=False)
            else:
                issue = self._monthly_issue(item0, sources, {oid: omap.get(oid, {}) for oid in oids}, state, channel)
            if related:
                refund = refund or state in ("REFUNDING", "REFUNDED")
                if not refund and state not in ("0", "1"):
                    return None
                # 同一账单在不同订单中指向两份合同或两家球房时，不能据此核销历史欠款。
                if not issue and any(len({text(it.get(f)) for it, _ in sources if text(it.get(f))}) > 1
                                     for f in ("contractId", "contractNo", "clubName", "tableNo")):
                    issue = "跨月订单的账单归属不一致"
                if not issue and state == "1" and not refund:
                    if not contract and not club:
                        issue = "跨月账单缺少合同和球房"
                    elif all(text(omap[oid].get("paymentState")) not in ("", "PAY_SUCCESS") for oid in oids):
                        issue = "跨月账单与订单支付状态不一致"
            order_no = text(order0.get("orderNo")) or text(detail.get("orderNo"))
            return Bill(
                key, contract, club, no, count, state, trial, payable, first_oid,
                refund, int(pay_raw) if pay_raw.isdigit() else (-1 if pay_raw else None),
                issue=issue, channel=channel, order_no=order_no,
                order_original=(text(order0.get("originalPrice")) or text(detail.get("originalPrice"))
                                or text(cinfo.get("totalRent"))),
                order_price=text(order0.get("price")) or text(detail.get("price")),
                rent=bill_field("rent"), total_rent=bill_field("totalRent"),
                bill_price=bill_field("price"), discount_amount=bill_field("discountAmount"),
                bill_payable=bill_payable)

        # 先取本期账单，跨月只复用已查询的合同、订单详情和流水，不另发请求。
        result = []
        for key, item in base_by_id.items():
            bill = build_bill(key, item, entries_by_bill.get(key, []), linked_orders.get(key, []))
            if bill is not None:
                result.append(bill)

        # 一个系统 ID 只能指向一个账期。当期主表优先，其他账期间互相矛盾的 ID 不采用。
        periods = {}
        for period, key in related_sources:
            periods.setdefault(key, set()).add(period)
        for (period, key), sources in related_sources.items():
            if key in base_by_id or len(periods[key]) != 1:
                continue
            live = [(item, oid) for item, oid in sources if text(item.get("delFlag")) != "2"
                    and text(omap[oid].get("delFlag")) != "2"]
            if not live:
                for oid in dict.fromkeys(oid for _, oid in sources):
                    revoked = Bill(key, "", "", "", 0, "deleted", None, "", oid)
                    self.related_bills.setdefault(period, []).append(revoked)
                continue
            else:
                # 同一账单多次发起支付时优先取成功订单的编号和金额，仍保留全部有效版本交叉核对。
                live.sort(key=lambda pair: (text(pair[0].get("paymentState")) != "1",
                                            text(omap[pair[1]].get("paymentState")) != "PAY_SUCCESS"))
                oids = list(dict.fromkeys(oid for _, oid in live))
                bill = build_bill(key, live[0][0], live, oids, related=True)
            if bill is not None:
                self.related_bills.setdefault(period, []).append(bill)
        return result


class PaymentSignals(QObject):
    done = Signal(object)
    failed = Signal(str)
    progress = Signal(int, int)


class PaymentTask(QRunnable):
    """后台读取和解析完整批次，窗口仅接收已校验结果。"""

    def __init__(self, action):
        super().__init__()
        self.action = action
        self.cancel = Event()
        self.signals = PaymentSignals()

    def run(self):
        try:
            result = self.action(self.cancel.is_set, self.signals.progress.emit)
            if self.cancel.is_set():
                raise InterruptedError
            self.signals.done.emit(result)
        except InterruptedError:
            self.signals.failed.emit("已取消，保留原数据。")
        except requests.RequestException:
            self.signals.failed.emit("租赁接口连接失败，请检查地址、证书或网络。")
        except (ValueError, PermissionError) as error:
            self.signals.failed.emit(str(error) if isinstance(error, ValueError) else "文件没有读写权限。")
        except Exception:
            self.signals.failed.emit("读取失败，请检查文件格式或接口数据。")
        finally:
            self.action = None


def fetch_bills(auth, month, cancelled, progress, *, with_meta=False):
    if month < CUTOVER or month_key(*month.split("-")) != month:
        raise ValueError("历史月份不请求接口。")
    if cancelled():
        raise InterruptedError
    with requests.Session() as session:
        token = login(session, auth) if isinstance(auth, dict) else auth
        client = LeaseClient(service_url(), token, session, cancelled)
        bills = client.fetch(month, progress)
        if not with_meta:
            return bills
        meta = client.table_meta()
        if client.related_bills:
            meta["related_bills"] = client.related_bills
        if cancelled():
            raise InterruptedError
        return bills, meta


def fetch_bill_window(token, month, cancelled, progress):
    """一次登录读取相邻账期和一份设备档案，整批完成后才交给台账。"""
    months = sync_months(month)
    batches, related = {}, {}
    last_percent = -1

    # 三个月共用进度条。合并同一百分比的通知，留出最后一步核对合同和球桌清单。
    def report(done, total):
        nonlocal last_percent
        percent = (len(batches) * 99 + done * 99 // max(1, total)) // len(months)
        if percent != last_percent:
            last_percent = percent
            progress(percent, 100)

    with requests.Session() as session:
        client = LeaseClient(service_url(), token, session, cancelled, cache_reads=True)
        for period in months:
            if cancelled():
                raise InterruptedError
            report(0, 1)
            batches[period] = client.fetch(period, report)
            for other, entries in client.related_bills.items():
                related.setdefault(other, []).extend(entries)
        if cancelled():
            raise InterruptedError
        meta = client.table_meta()
        if cancelled():
            raise InterruptedError

    # 整月主表已核对过关联订单，不能再用相邻月的订单副本覆盖。保留窗口外的补缴与预付。
    extra = {m: list(dict.fromkeys(entries)) for m, entries in related.items() if not batches.get(m)}
    if extra:
        meta["related_bills"] = extra
    progress(100, 100)
    return batches, meta
