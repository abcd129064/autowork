"""只读租赁账单，按用户选中的账期返回完整快照。"""
from base64 import b64decode
from dataclasses import replace
import re
from threading import Event
from urllib.parse import urlsplit

import requests
from PySide6.QtCore import QObject, QRunnable, Signal

from core.payment_ledger import Bill, CUTOVER, month_key, period_of, text

VALID_METHODS = ("WX_PAY", "MANUAL", "ALI_PAY")


def merge_channel(*values):
    parts = {p for v in values for p in text(v).split("+") if p}
    return "+".join(sorted(parts))


def _channel_set(data):
    rows = data if isinstance(data, list) else (data or {}).get("rows", []) if isinstance(data, dict) else []
    return {text(r.get("paymentMethod")) for r in rows
            if isinstance(r, dict) and text(r.get("paymentState")) == "PAY_SUCCESS"
            and text(r.get("paymentMethod")) in VALID_METHODS}
from workers.table_worker import API1_BASE, DEFAULT_HEADERS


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
        self.base = base.rstrip("/") + "/system/leaseOrder/"
        self.session = session
        self.headers = {**DEFAULT_HEADERS, "Authorization": "Bearer " + token}
        self.cancelled = cancelled

    def get(self, route, **params):
        if self.cancelled():
            raise InterruptedError
        response = self.session.get(self.base + route, headers=self.headers, params=params,
                                    timeout=(5, 15), allow_redirects=False)
        return _body(response)

    def orders(self):
        """列表不支持按月筛选，按总数校验分页，防止部分结果替换旧快照。"""
        seen = set()
        total = None
        for page in range(1, 51):
            body = self.get("list", pageNum=page, pageSize=1000)
            data = body.get("data")
            source = data if isinstance(data, dict) else body
            rows = source.get("rows", source.get("lists", data))
            count = source.get("total", body.get("total"))
            if not isinstance(rows, list) or not text(count).isdigit():
                raise ValueError("订单列表缺少行或总数，未更新。")
            if total is not None and total != int(count):
                raise ValueError("分页期间订单总数发生变化，请重新同步。")
            total = int(count)
            for row in rows:
                key = text(row.get("id")) if isinstance(row, dict) else ""
                if not key.isdigit() or key in seen:
                    raise ValueError("订单编号缺失或分页重复，未更新。")
                seen.add(key)
                yield row
            if len(seen) == total:
                return
            if not rows or len(seen) > total:
                break
        raise ValueError("订单列表未取全，保留原数据。")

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

    def fetch(self, month, progress):
        if month < CUTOVER or month_key(*month.split("-")) != month:
            raise ValueError("历史月份不请求接口。")
        orders = [order for order in self.orders() if self._in_scope(order, month)]
        unique, facts_by_id = {}, {}
        sources, order_method = {}, {}
        for index, order in enumerate(orders, 1):
            progress(index, len(orders))
            order_id = text(order["id"])
            method = text(order.get("paymentMethod"))
            order_method[order_id] = method if method in VALID_METHODS else ""
            entries = self.get("contractInfoList/" + order_id).get("data")
            if not isinstance(entries, list):
                raise ValueError("月度账单响应不完整，未更新。")
            detail = None
            for item in entries:
                if not isinstance(item, dict):
                    raise ValueError("无法识别月度账单。")
                if period_of(item) != month:
                    continue
                key = text(item.get("id"))
                if not key:
                    raise ValueError("账单缺失系统编号，未更新。")
                sources.setdefault(key, set()).add(order_id)
                if detail is None and any(not item.get(k) and not order.get(k)
                                          for k in ("contractNo", "clubName")):
                    detail = self.get(order_id).get("data")
                    if not isinstance(detail, dict) or text(detail.get("id")) != order_id:
                        raise ValueError("订单详情缺失或编号不符，未更新。")

                def value(k):
                    return text(item.get(k)) or text((detail or {}).get(k)) or text(order.get(k))

                contract = value("contractNo")
                if not contract and detail:
                    nos = {text(n) for n in detail.get("contractNoList") or [] if text(n)}
                    contract = next(iter(nos)) if len(nos) == 1 else ""

                count = value("equipmentNum")
                item_count = text(item.get("equipmentNum"))
                pay_count = text(item.get("payNum"))
                trial = {"true": True, "false": False, "0": False, "1": True}.get(
                    text(item.get("isTrial")).lower())
                bill = Bill(key, contract, value("clubName"), value("tableNo"),
                            int(count) if count.isdigit() else 0, text(item.get("paymentState")),
                            trial, text(item.get("payableAmount")), order_id,
                            order.get("paymentState") in ("REFUNDING", "REFUNDED"),
                            int(pay_count) if pay_count.isdigit() else (-1 if pay_count else None),
                            channel=order_method[order_id])
                facts = (item_count, bill.state, bill.trial, bill.payable, bill.pay_count)
                old = unique.get(key)
                if old is None:
                    facts_by_id[key] = facts
                else:
                    # 同一账单可能被多个订单的 contractInfoList 同时返回。球房、桌号回退值
                    # 与订单退款态、支付渠道差异直接合并；账单自身字段不一致时只把这笔隔离
                    # 到待核，不中断整月同步。冲突比对始终以首次读到的值为基准。
                    bill = Bill(key, old.contract or bill.contract, old.club or bill.club,
                                old.no or bill.no, bill.count if item_count else old.count,
                                old.state, old.trial, old.payable, old.order,
                                old.refund or bill.refund, old.pay_count, old.issue,
                                merge_channel(old.channel, bill.channel))
                    old_facts = facts_by_id[key]
                    if facts != old_facts:
                        labels = ("设备数", "支付状态", "试用标记", "减免后金额", "实付桌数")
                        fmt = lambda v: "空" if v is None or v == "" else str(v)
                        diffs = [f"{label} {fmt(a)} / {fmt(b)}"
                                 for label, a, b in zip(labels, old_facts, facts) if a != b]
                        note = f"订单 {old.order} 与 {order_id} 返回值不一致（{'；'.join(diffs)}）"
                        bill = replace(bill, issue=f"{bill.issue}；{note}" if bill.issue else note)
                unique[key] = bill

        # 已付账单按来源订单查 PAY_SUCCESS 流水判定微信/手动。流水查询失败回退订单级渠道，
        # 不让渠道信息拖垮整月账单更新；取消操作仍然立即中断。
        paid_orders = {oid for b in unique.values() if b.state == "1" for oid in sources.get(b.id, ())}
        methods = {}
        for oid in sorted(paid_orders, key=lambda x: int(x) if x.isdigit() else 0):
            if self.cancelled():
                raise InterruptedError
            found = set()
            try:
                found = _channel_set(self.get("paymentRecords/" + oid).get("data"))
            except InterruptedError:
                raise
            except Exception:
                found = set()
            methods[oid] = found or ({order_method[oid]} if order_method.get(oid) else set())
        result = []
        for b in unique.values():
            if b.state == "1":
                chans = set().union(*(methods.get(oid, set()) for oid in sources.get(b.id, ())))
                b = replace(b, channel="+".join(sorted(chans)))
            result.append(b)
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


def fetch_bills(auth, month, cancelled, progress):
    if month < CUTOVER or month_key(*month.split("-")) != month:
        raise ValueError("历史月份不请求接口。")
    if cancelled():
        raise InterruptedError
    with requests.Session() as session:
        token = login(session, auth) if isinstance(auth, dict) else auth
        return LeaseClient(service_url(), token, session, cancelled).fetch(month, progress)
