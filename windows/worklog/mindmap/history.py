# -*- coding: utf-8 -*-
"""思维导图画布操作的撤销/重做栈，不依赖 Qt。"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

MAX_HISTORY = 50


@dataclass
class HistoryEntry:
    """一条可撤销操作：undo/redo 都只调数据层函数，能在工作线程里安全执行。"""

    label: str
    undo: Callable[[], object]
    redo: Callable[[], object]
    meta: dict = field(default_factory=dict)


class HistoryStack:
    """线性撤销栈：peek 与 commit 分开，异步执行成功后才移动指针，失败不丢条目。"""

    def __init__(self, limit: int = MAX_HISTORY):
        self._limit = max(1, int(limit))
        self._undo: list[HistoryEntry] = []
        self._redo: list[HistoryEntry] = []

    @property
    def limit(self) -> int:
        return self._limit

    def push(self, entry: HistoryEntry):
        self._undo.append(entry)
        if len(self._undo) > self._limit:
            del self._undo[:-self._limit]
        self._redo.clear()

    def can_undo(self) -> bool:
        return bool(self._undo)

    def can_redo(self) -> bool:
        return bool(self._redo)

    def peek_undo(self):
        return self._undo[-1] if self._undo else None

    def peek_redo(self):
        return self._redo[-1] if self._redo else None

    def commit_undo(self):
        entry = self._undo.pop()
        self._redo.append(entry)
        return entry

    def commit_redo(self):
        entry = self._redo.pop()
        self._undo.append(entry)
        return entry

    def clear(self):
        self._undo.clear()
        self._redo.clear()

    def undo_depth(self) -> int:
        return len(self._undo)

    def redo_depth(self) -> int:
        return len(self._redo)


__all__ = ["HistoryEntry", "HistoryStack", "MAX_HISTORY"]
