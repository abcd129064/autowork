"""按球桌管理设备 ID 逐台核对历史绑定，保留同号设备和两侧差异。"""
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from datetime import datetime

from core.payment_ledger import Binding, HISTORY, text


@dataclass(frozen=True)
class DeskDifference:
    kind: str
    current: Binding | None
    history: Binding | None
    candidates: tuple[Binding, ...] = ()
    device_id: str = ""

    @property
    def can_correct_name(self):
        # 重号、移场和已改号设备的 ID 冲突不能当作名称笔误。
        old, new = self.history, self.current
        return bool(self.kind == "场地不符" and self.device_id and old and new and not self.candidates
                    and new.venue and old.venue == new.venue and new.no and old.no.upper() == new.no.upper()
                    and old.club and new.club and old.club != new.club)

    @property
    def resolution_key(self):
        if self.can_correct_name:
            return (*_history_key(self.history), self.current.club, self.device_id)
        if self.kind == "仅历史台账" and self.history:
            return _history_key(self.history)
        return None


def _history_key(row):
    # 行号会随重新预填变化，同一球房换了场地或合同也需要重新核对。
    return text(row.club), text(row.venue), text(row.no).upper(), text(row.code)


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

    def __init__(self, history, devices, resolutions=()):
        self.rows = []
        self.devices = {}
        self.differences = []
        self.resolved_differences = []
        self._notes = {}
        self.flags = {}
        self.filled = set()
        self.renamed = {}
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
        if resolutions:
            self._match_resolutions(resolutions)

    def _match_resolutions(self, records):
        # 多录保留原四项标识。更名还须核对当前名称和设备 ID，换机后重新确认。
        counts = Counter(d.resolution_key for d in self.differences)
        for record in records:
            key = tuple(record["identity"])
            if counts[key] == 1:
                self._notes[key] = record["note"]

        # 当前清单复用原绑定行号，年度只计一桌。历史行保留原名和合同，供补缴核对。
        pending, paired = [], {}
        for entry in self.differences:
            if entry.resolution_key not in self._notes:
                pending.append(entry)
                continue
            if entry.can_correct_name:
                old, new = entry.history, entry.current
                row = replace(old, club=new.club, no=new.no)
                paired[new.row] = row
                self.devices[row.row] = self.devices.pop(new.row)
                self.flags.pop(new.row)
                self.renamed[row.row] = old.club
                entry = replace(entry, current=row)
            self.resolved_differences.append(entry)
        if paired:
            self.rows = [paired.get(r.row, r) for r in self.rows]
        self.differences = pending

    def difference_note(self, entry):
        note = self._notes.get(entry.resolution_key)
        if note is None:
            return ""
        action = "球房更名" if entry.can_correct_name else "原表多录"
        return f"{action}　{note}".rstrip()

    def resolution_records(self, notes=None):
        notes = self._notes if notes is None else notes
        return [{"identity": list(key), "note": note} for key, note in notes.items()]

    def review(self, entries, note):
        """一批更名必须来自同一场地、同一对新旧名称，任一条失效则整批不保存。"""
        if not entries:
            raise ValueError("没有选中设备差异。")
        if note is not None and (not isinstance(note, str) or len(note.strip()) > 100):
            raise ValueError("备注不能超过 100 字。")
        if len(entries) > 1:
            groups = {(e.current.venue, e.history.club, e.current.club) for e in entries if e.can_correct_name}
            if note is None or len(groups) != 1 or not all(e.can_correct_name for e in entries):
                raise ValueError("只能批量确认同一场地、同一组新旧球房名称。")

        source = self.resolved_differences if note is None else self.differences
        counts = Counter(d.resolution_key for d in source)
        notes = self._notes.copy()
        for entry in entries:
            key = entry.resolution_key
            if not key or entry not in source or counts[key] == 0:
                raise ValueError("这条差异已变化或无法处理，请重新核对。")
            if counts[key] != 1:
                raise ValueError("历史台账有多条相同记录，无法唯一确认。")
            counts[key] = 0
            if note is None:
                del notes[key]
            else:
                notes[key] = note.strip()
        return self.resolution_records(notes)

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
        self.differences.append(DeskDifference(kind, row, unique, candidates, text(device["id"])))


def row_label(number):
    return f"设备 ID {abs(number)}" if number < 0 else f"第 {number} 行"
