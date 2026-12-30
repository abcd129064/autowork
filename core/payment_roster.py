"""按球桌管理设备 ID 逐台核对历史绑定，保留同号设备和两侧差异。"""
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import datetime

from core.payment_ledger import Binding, HISTORY, text


@dataclass(frozen=True)
class DeskDifference:
    kind: str
    current: Binding | None
    history: Binding | None
    candidates: tuple[Binding, ...] = ()


def _version_pair(group, previous):
    """同号的手动退单和自动在用设备，必须在同一场地各自找到唯一的台账行。"""
    if len(group) != 2 or len(previous) != 2:
        return None
    versions = {text(d.get("tableType")): d for d in group}
    manual, auto = versions.get("2"), versions.get("1")
    if not manual or not auto or text(manual.get("status")) != "2" or text(auto.get("status")) != "0":
        return None

    # 仅凭安装先后不能区分换版、移场和重名。台账也要能分出退单行和在用合同。
    site = text(auto.get("roomName")), text(auto.get("roomCode"))
    if not all(site) or not text(auto.get("name")):
        return None
    if site != (text(manual.get("roomName")), text(manual.get("roomCode"))):
        return None
    if any((r.club, r.venue) != site for r in previous):
        return None
    try:
        before = datetime.fromisoformat(text(manual.get("createTime")))
        after = datetime.fromisoformat(text(auto.get("createTime")))
        if before >= after:
            return None
    except (TypeError, ValueError):
        return None
    closed = [r for r in previous if r.mode == "退单" and not r.code]
    active = [r for r in previous if r.mode != "退单" and r.state == "生效中" and r.code]
    if len(closed) == len(active) == 1:
        return {"2": closed[0], "1": active[0]}
    return None


class DeviceRoster:
    """按桌号和场地配对，手动改自动时分别保留两台设备的历史。"""

    def __init__(self, history, devices):
        self.rows = []
        self.devices = {}
        self.differences = []
        self.flags = {}
        self.filled = set()
        self.replaced = {}
        self.upgraded = set()
        if not devices:
            self.rows = history
            return

        old = defaultdict(list)
        current = defaultdict(list)
        ids = set()
        for row in history:
            old[row.no.strip().upper()].append(row)
        for device in devices:
            raw = text(device.get("id")) if isinstance(device, dict) else ""
            if not raw.isdecimal() or int(raw) <= 0 or int(raw) in ids:
                raise ValueError("球桌清单存在无效或重复的设备 ID，保留原数据。")
            ids.add(int(raw))
            current[text(device.get("name")).upper()].append(device)

        for no, group in current.items():
            previous = old.get(no, [])
            pair = _version_pair(group, previous)
            if pair:
                self.replaced[pair["2"].row] = pair["1"].row
                self.upgraded.add(pair["1"].row)
                for device in group:
                    row = pair[text(device["tableType"])]
                    self.rows.append(row)
                    self.devices[row.row] = device
                continue
            for device in group:
                self._include(device, previous, len(group))
        # 只有移入桌号仍对应原设备和场地时，才从待核清单移除移出桌号。
        moved = {(r.club, r.venue, r.moved_from.upper()) for r in self.rows
                 if r.moved_from and r.renamed_id == text(self.devices[r.row]["id"])}
        for no, group in old.items():
            if no not in current:
                self.differences.extend(DeskDifference("仅历史台账", None, row) for row in group
                                        if len(group) != 1 or (row.club, row.venue, no) not in moved)

    def _include(self, device, previous, count):
        club = text(device.get("roomName"))
        venue = text(device.get("roomCode"))
        no = text(device.get("name"))
        prior = previous[0] if len(previous) == 1 else None
        if count > 1 or len(previous) > 1 or (prior and prior.renamed_id and prior.renamed_id != text(device["id"])):
            kind = "重复桌号"
        elif not venue or not club:
            kind = "场地缺失"
        elif not no:
            kind = "场地不符"
        elif not prior:
            kind = None
        elif (prior.venue and venue != prior.venue) or (prior.club and club != prior.club):
            kind = "场地不符"
        else:
            # 只给接口月份补场地，历史台账和跨月补缴仍用原行核对。
            if not prior.venue or not prior.club:
                prior = replace(prior, club=club, venue=venue)
                self.filled.add(prior.row)
            self.rows.append(prior)
            self.devices[prior.row] = device
            return

        # 新装设备沿用负设备 ID 参与账单匹配，原表没有同号记录不算设备差异。
        row = Binding(-int(device["id"]), club, venue, no, "", text(device.get("sales")),
                      "", "待核对" if kind else "未录台账",
                      "", {month: "/" for month in HISTORY})
        self.devices[row.row] = device
        self.rows.append(row)
        if not kind:
            return
        self.flags[row.row] = kind
        unique = prior if kind in ("场地缺失", "场地不符") else None
        candidates = tuple(previous) if kind == "重复桌号" else ()
        self.differences.append(DeskDifference(kind, row, unique, candidates))


def row_label(number):
    return f"设备 ID {abs(number)}" if number < 0 else f"第 {number} 行"
