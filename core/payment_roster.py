"""按球桌管理设备 ID 逐台核对历史绑定，保留同号设备和两侧差异。"""
from collections import defaultdict
from dataclasses import dataclass, replace

from core.payment_ledger import Binding, HISTORY, text


@dataclass(frozen=True)
class DeskDifference:
    kind: str
    current: Binding | None
    history: Binding | None
    candidates: tuple[Binding, ...] = ()


class DeviceRoster:
    """桌号唯一且场地信息没有冲突时，沿用台账行号和合同编号。"""

    def __init__(self, history, devices):
        self.rows = []
        self.devices = {}
        self.differences = []
        self.flags = {}
        self.filled = set()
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
            for device in group:
                self._include(device, previous, len(group))
        for no, group in old.items():
            if no not in current:
                self.differences.extend(DeskDifference("仅历史台账", None, row) for row in group)

    def _include(self, device, previous, count):
        club = text(device.get("roomName"))
        venue = text(device.get("roomCode"))
        no = text(device.get("name"))
        prior = previous[0] if len(previous) == 1 else None
        if count > 1 or len(previous) > 1:
            kind = "重复桌号"
        elif not prior:
            kind = "仅球桌管理"
        elif not venue or not club:
            kind = "场地缺失"
        elif not no or (prior.venue and venue != prior.venue) or (prior.club and club != prior.club):
            kind = "场地不符"
        else:
            # 只给接口月份补场地，历史台账和跨月补缴仍用原行核对。
            if not prior.venue or not prior.club:
                prior = replace(prior, club=club, venue=venue)
                self.filled.add(prior.row)
            self.rows.append(prior)
            self.devices[prior.row] = device
            return

        # 负数只在内部标识设备，和表格行号分开。清单中的设备编码不能作合同号。
        row = Binding(-int(device["id"]), club, venue, no, "", text(device.get("sales")),
                      "", "未录台账" if kind == "仅球桌管理" else "待核对",
                      "", {month: "/" for month in HISTORY})
        self.devices[row.row] = device
        self.rows.append(row)
        self.flags[row.row] = kind
        unique = prior if kind in ("场地缺失", "场地不符") else None
        candidates = tuple(previous) if kind == "重复桌号" else ()
        self.differences.append(DeskDifference(kind, row, unique, candidates))


def row_label(number):
    return f"设备 ID {abs(number)}" if number < 0 else f"第 {number} 行"
