"""只读租赁账单，按用户选中的账期返回完整快照。"""
from base64 import b64decode
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime
import re
from threading import Event, local
from urllib.parse import urlsplit

import requests
from PySide6.QtCore import QObject, QRunnable, Signal

from core.payment_ledger import Bill, CUTOVER, is_test_bill, month_key, period_of, text

VALID_METHODS = ("WX_PAY", "MANUAL", "ALI_PAY")


def merge_channel(*values):
    parts = {p for v in values for p in text(v).split("+") if p}
    return "+".join(sorted(parts))


def _channel_set(data):
    rows = data if isinstance(data, list) else (data or {}).get("rows", []) if isinstance(data, dict) else []
    return {text(r.get("paymentMethod")) for r in rows
            if isinstance(r, dict) and text(r.get("paymentState")) == "PAY_SUCCESS"
            and text(r.get("paymentMethod")) in VALID_METHODS}
from workers.table_worker import API1_BASE, BASE_URL as LISTEXT_URL, DEFAULT_HEADERS

LISTEXT_FIXED_PARAMS = {
    "roomName": "", "roomInfo": "", "roomStatus": "", "calculated": "", "sales": "", "code": "",
    "name": "", "deviceVersion": "", "tableType": "", "contractStatus": "", "feeStatus": "",
    "startTime": "", "endTime": "", "billingStartDate": "", "billingEndDate": "",
    "contractEndStartDate": "", "contractEndEndDate": "", "startLastPlay": "", "endLastPlay": "",
    "status": "", "unlinedays": "", "nomatchdays": "", "onlineStatus": "",
}


def service_url():
    """与运维共用 HTTPS 域名，租赁后台使用独立的认证路径。"""
    return API1_BASE.rstrip("/") + "/xqzs/prod-api"


def _body(response):
    if response.status_code in (401, 403):
        raise ValueError("登录已失效或没有账单权限。")
    if not 200 <= response.status_code < 300:
        raise ValueError(f"收款接口返回 HTTP {response.status_code}，保留原数据。")
    try:
        body = response.json()
    except ValueError:
        raise ValueError("收款接口未返回 JSON。") from None
    if not isinstance(body, dict):
        raise ValueError("收款接口响应格式不正确。")
    if text(body.get("code")) in ("401", "403"):
        raise ValueError("登录已失效或没有账单权限。")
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


def login(session, credentials):
    try:
        body = _body(session.post(service_url() + "/login", json=credentials,
                                  timeout=(5, 15), allow_redirects=False))
    except ValueError:
        raise ValueError("登录失败，请检查账号、密码及验证码。") from None
    if not body.get("token"):
        raise ValueError("后台没有返回登录令牌。")
    return body["token"]


class LeaseClient:
    def __init__(self, base, token, session, cancelled):
        origin = urlsplit(base)
        if (origin.scheme != "https" or not origin.hostname or origin.username or
                origin.password or origin.query or origin.fragment):
            raise ValueError("租赁接口需使用有效的 HTTPS 服务地址。")
        token = re.sub(r"(?i)^Bearer\s+", "", token.strip()).strip()
        if not token or not token.isascii() or any(c.isspace() for c in token):
            raise ValueError("请填写有效的租赁后台令牌。")
        self.api_base = base.rstrip("/") + "/system/"
        self.base = self.api_base + "leaseOrder/"
        self.session = session
        self.headers = {**DEFAULT_HEADERS, "Authorization": "Bearer " + token}
        self.cancelled = cancelled
        self._cmap_cache = None

    def get(self, route, **params):
        return self._get_url(self.base + route, **params)

    def _get_url(self, url, **params):
        if self.cancelled():
            raise InterruptedError
        response = self.session.get(url, headers=self.headers, params=params,
                                    timeout=(5, 15), allow_redirects=False)
        return _body(response)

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
    def _in_scope(order, month):
        # 逗号串只用于跳过能明确排除的订单。归属仍按账单年月，不能按下单时间。
        parts = re.split(r"[,，、]", text(order.get("months")))
        explicit = set()
        for part in parts:
            match = re.fullmatch(r"(\d{4})[-/]?(0?[1-9]|1[0-2])", part.strip())
            if not match:
                return True
            explicit.add(month_key(*match.groups()))
        return month in explicit

    def _contract_map(self, month_bills):
        """contractId -> 合同记录（提供 contractNo、clubName）；列表缺档的合同逐个单查兜底。"""
        cmap = {}
        for row in self._paged(self.api_base + "contract/list", "合同"):
            cid = text(row.get("id"))
            if cid:
                cmap[cid] = row
        extra_ids = []
        for item in month_bills:
            cid = text(item.get("contractId"))
            if cid and cid not in cmap and cid not in extra_ids:
                extra_ids.append(cid)
        for cid in extra_ids:
            if self.cancelled():
                raise InterruptedError
            try:
                data = self._get_url(self.api_base + "contract/" + cid).get("data")
            except ValueError:
                data = None
            if isinstance(data, dict):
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
            return cid, _body(resp).get("data")

        out = {}
        with ThreadPoolExecutor(max_workers=12) as pool:
            for cid, data in pool.map(one, list(cids)):
                if isinstance(data, dict) and text(data.get("id")):
                    out[text(data["id"])] = data
        return out

    def _listext_cancel_dates(self):
        """从免认证 listext 全量分页拉取有退单/取消日期的记录（pageSize 上限 1000，分页键 pageNo）。"""
        rows, total = [], None
        for page in range(1, 11):
            if self.cancelled():
                raise InterruptedError
            params = {"pageNo": page, "pageSize": 1000, **LISTEXT_FIXED_PARAMS}
            resp = self.session.get(LISTEXT_URL, params=params, headers=DEFAULT_HEADERS,
                                    timeout=(5, 15), allow_redirects=False)
            body = resp.json() if resp.status_code == 200 else {}
            inner = body.get("data") if isinstance(body, dict) else None
            if not isinstance(inner, dict) or text(body.get("code")) != "200":
                raise ValueError("球桌 listext 接口未返回成功数据。")
            batch = inner.get("lists") or []
            total = int(inner.get("count") or 0)
            rows.extend(x for x in batch if isinstance(x, dict) and text(x.get("cancelOrderDate")))
            if page * 1000 >= total:
                return [{"name": text(x.get("name")), "roomName": text(x.get("roomName")),
                         "roomCode": text(x.get("roomCode")), "cancelOrderDate": text(x.get("cancelOrderDate"))}
                        for x in rows]
            if not batch:
                break
        raise ValueError("球桌 listext 列表未取全。")

    def table_meta(self):
        """拉取逐桌附加信息：安装时间、合同编号/开始时间（含子合同补查）与 listext 退单日期。"""
        eq_rows = [e for e in self._paged(self.api_base + "equipment/list", "设备")
                   if text(e.get("delFlag")) != "2"]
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
            contracts[str(cid)] = {"contractNo": text(c.get("contractNo")),
                                   "startTime": text(c.get("startTime"))}

        try:
            cancels = self._listext_cancel_dates()
            warning = ""
        except InterruptedError:
            raise
        except Exception as exc:
            # listext 是独立外部系统，偶发失败不应拖垮主账单同步；只把退单日期置空并记录原因。
            cancels = []
            warning = str(exc) or "球桌退单日期接口暂不可用"

        return {
            "equipments": [{"id": e.get("id"), "tableNo": text(e.get("tableNo")),
                            "clubName": text(e.get("clubName")), "contractId": e.get("contractId"),
                            "contractNo": text(e.get("contractNo")), "installTime": text(e.get("installTime")),
                            "createTime": text(e.get("createTime"))} for e in eq_rows if text(e.get("tableNo"))],
            "contracts": contracts,
            "cancel_dates": cancels,
            "warning": warning,
            "updated": datetime.now().strftime("%Y-%m-%d %H:%M"),
        }

    @staticmethod
    def _trial_flag(raw):
        return {"true": True, "false": False, "0": False, "1": True}.get(text(raw).lower())

    def fetch(self, month, progress):
        if month < CUTOVER or month_key(*month.split("-")) != month:
            raise ValueError("历史月份不请求接口。")
        year, mon = int(month[:4]), int(month[5:7])
        # 月度账单主表走 contractInfo/list：续租合同当月未付款账单还没生成 leaseOrder，
        # 只靠 leaseOrder/contractInfoList 会整批漏掉未付账单。订单侧数据只用来补减免后金额、
        # 订单号、退款态与支付渠道，并交叉核对跨订单返回值是否一致。
        month_bills = [item for item in self._paged(
            self.api_base + "contractInfo/list", "月度账单", year=year, month=mon)
            if text(item.get("delFlag")) != "2" and period_of(item) == month]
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
        for index, order in enumerate(scan_orders, 1):
            if self.cancelled():
                raise InterruptedError
            order_id = text(order["id"])
            entries = self.get("contractInfoList/" + order_id).get("data")
            if not isinstance(entries, list):
                raise ValueError("月度账单响应不完整，未更新。")
            for item in entries:
                if not isinstance(item, dict):
                    raise ValueError("无法识别月度账单。")
                if period_of(item) != month:
                    continue
                key = text(item.get("id"))
                if not key:
                    raise ValueError("账单缺失系统编号，未更新。")
                base_by_id.setdefault(key, item)
                linked_orders.setdefault(key, [])
                if order_id not in linked_orders[key]:
                    linked_orders[key].append(order_id)
                entries_by_bill.setdefault(key, []).append((item, order_id))
            progress(index, max(1, len(scan_orders)))

        records_cache = {}

        def methods_for(oids):
            chans = set()
            for oid in oids:
                if oid not in records_cache:
                    if self.cancelled():
                        raise InterruptedError
                    order_method = text(omap.get(oid, {}).get("paymentMethod"))
                    fallback = {order_method} if order_method in VALID_METHODS else set()
                    try:
                        found = _channel_set(self.get("paymentRecords/" + oid).get("data"))
                    except InterruptedError:
                        raise
                    except Exception:
                        found = set()
                    records_cache[oid] = found or fallback
                chans |= records_cache[oid]
            return "+".join(sorted(chans))

        details_cache = {}

        def order_detail(order_id):
            # 个别未付款账单的 leaseOrderId 指向已删除或异常订单；单查详情只作兜底，
            # 查不到不能拖垮整月账单（登录失效除外，必须立即中断）。
            if order_id not in details_cache:
                try:
                    data = self.get(order_id).get("data")
                except ValueError as exc:
                    if "登录已失效" in str(exc) or "账单权限" in str(exc):
                        raise
                    data = None
                details_cache[order_id] = data if isinstance(data, dict) and text(data.get("id")) == order_id else {}
            return details_cache[order_id]

        result = []
        for key, item0 in base_by_id.items():
            sources = entries_by_bill.get(key, [])
            cinfo = cmap.get(text(item0.get("contractId")), {})
            oids = linked_orders.get(key, [])
            first_oid = oids[0] if oids else ""
            order0 = omap.get(first_oid, {})

            def pick(field, fallback=""):
                return (text(item0.get(field))
                        or next((text(it.get(field)) for it, _ in sources if text(it.get(field))), "")
                        or text(cinfo.get(field)) or fallback)

            contract = pick("contractNo")
            club = pick("clubName") or text(order0.get("clubName"))
            detail = {}
            if not contract or not club:
                for oid in oids:
                    detail = order_detail(oid)
                    if contract and club:
                        break
            if not contract:
                contract = text(detail.get("contractNo")) or text(order0.get("contractNo"))
                nos = {text(n) for n in detail.get("contractNoList") or [] if text(n)}
                if not contract and len(nos) == 1:
                    contract = next(iter(nos))
            club = club or text(detail.get("clubName")) or text(order0.get("clubName"))
            no = pick("tableNo") or text(detail.get("tableNo")) or text(order0.get("tableNo"))

            # 先用解析出的合同号与球房名剔除测试单，避免测试合同进冲突或触发流水查询。
            state = text(item0.get("paymentState")) or (
                text(sources[0][0].get("paymentState")) if sources else "")
            probe = Bill(key, contract, club, no, 0, state, None, "", first_oid)
            if is_test_bill(probe):
                continue
            # 已失效（EXPIRED）合同仍会被后台定时任务生成月度未付账单（实测 EXPIRED 无已付账单），
            # 它们对应已换签/退单/买断的旧合同，挂上桌台只会把已付或买断覆盖成未付，同步时直接丢弃。
            # 合同档案已删（无合同号且无球房名）的孤儿账单同理，不进快照也不进冲突列表。
            if text(cinfo.get("contractState")) == "EXPIRED" and state != "1":
                continue
            if not contract and not club:
                continue

            count_raw = text(item0.get("equipmentNum")) or (text(sources[0][0].get("equipmentNum")) if sources else "")
            pay_raw = text(item0.get("payNum")) or (text(sources[0][0].get("payNum")) if sources else "")
            c_count = text(cinfo.get("equipmentNum"))
            count = (int(count_raw) if count_raw.isdigit()
                     else (int(c_count) if c_count.isdigit() else 0))
            trial = self._trial_flag(item0.get("isTrial"))
            if trial is None and sources:
                trial = self._trial_flag(sources[0][0].get("isTrial"))
            # contractInfo/list 行上 payableAmount 为 null，减免后金额取订单侧 payableAmount；
            # 尚未生成订单的未付账单取 price（账单实际应付金额）。
            payable = (next((text(it.get("payableAmount")) for it, _ in sources
                             if text(it.get("payableAmount"))), "")
                       or text(item0.get("payableAmount")) or text(item0.get("price")))

            issue = ""
            base_facts = None
            for it, oid in sources:
                src_count = text(it.get("equipmentNum"))
                src_state = text(it.get("paymentState"))
                src_pay = text(it.get("payableAmount"))
                src_pc = text(it.get("payNum"))
                facts = (src_count, src_state, self._trial_flag(it.get("isTrial")), src_pay,
                         int(src_pc) if src_pc.isdigit() else (-1 if src_pc else None))
                if base_facts is None:
                    base_facts, first_src_oid = facts, oid
                elif facts != base_facts:
                    labels = ("设备数", "支付状态", "试用标记", "减免后金额", "收费设备数")
                    fmt = lambda v: "空" if v is None or v == "" else str(v)
                    diffs = [f"{label} {fmt(a)} / {fmt(b)}"
                             for label, a, b in zip(labels, base_facts, facts) if a != b]
                    note = f"订单 {first_src_oid} 与 {oid} 返回值不一致（{'；'.join(diffs)}）"
                    issue = f"{issue}；{note}" if issue else note

            refund = any(omap.get(oid, {}).get("paymentState") in ("REFUNDING", "REFUNDED") for oid in oids)
            channel = methods_for(oids) if state == "1" else ""
            order_no = (text(order0.get("orderNo")) or text(detail.get("orderNo"))
                        or next((text(omap[oid].get("orderNo")) for oid in oids[1:]
                                 if oid in omap and text(omap[oid].get("orderNo"))), ""))
            result.append(Bill(
                key, contract, club, no, count, state, trial, payable, first_oid,
                refund, int(pay_raw) if pay_raw.isdigit() else (-1 if pay_raw else None),
                issue=issue, channel=channel, order_no=order_no,
                order_original=(text(order0.get("originalPrice")) or text(detail.get("originalPrice"))
                                or text(cinfo.get("totalRent"))),
                order_price=text(order0.get("price")) or text(detail.get("price")),
                rent=text(item0.get("rent")), total_rent=text(item0.get("totalRent"))))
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
        if cancelled():
            raise InterruptedError
        return bills, meta
