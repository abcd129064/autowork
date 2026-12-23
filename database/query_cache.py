# -*- coding: utf-8 -*-
"""分页总数（COUNT）的短 TTL 筛选哈希缓存（纯标准库，无后端依赖）。

设计口径（P2-9）：
- COUNT 只在首次加载、筛选条件变化或本地写操作后执行；翻页（page_no 变化）
  复用同一筛选哈希对应的总数，避免每次翻页重扫全表 COUNT。
- 不使用 COUNT(*) OVER()（10 万行实测比独立 COUNT 慢一个数量级）。
- 缓存键含表作用域与筛选 (where, params) 的 SHA-1 哈希；本地写成功后显式
  invalidate(scope) 失效，TTL 作为跨进程/远端写入的兜底过期窗口。
"""
import hashlib
import threading
import time

DEFAULT_TTL_SECONDS = 15.0


def make_filter_hash(where: str, params) -> str:
    raw = repr((str(where or ""), tuple(params or ()))).encode("utf-8")
    return hashlib.sha1(raw).hexdigest()


def current_backend_key() -> tuple:
    """当前数据源路由身份（纯内存读取无 SQL）：隔离 MySQL↔SQLite 降级切换与切库。

    若不含此维度，同样的 WHERE 在 MySQL 与本地兜底库之间切换时会误命中对端缓存的总数。
    """
    from database import backend, table_db
    return (str(table_db.DB_PATH), backend.mysql_settings_generation(),
            str(backend.get_state()), bool(backend.is_mysql_test_mode()))


class FilterCountCache:
    """线程安全的有界 TTL 缓存，按 scope 分组失效，键含数据源身份。"""

    def __init__(self, ttl_seconds: float = DEFAULT_TTL_SECONDS,
                 max_entries: int = 512):
        self.ttl = float(ttl_seconds)
        self.max_entries = int(max_entries)
        self._lock = threading.Lock()
        self._data = {}  # (scope, backend_key, filter_hash) -> (expires_at, value)

    def get_or_compute(self, scope: str, filter_hash: str, compute, backend_key=None):
        bk = current_backend_key() if backend_key is None else backend_key
        key = (str(scope), bk, str(filter_hash))
        now = time.monotonic()
        with self._lock:
            hit = self._data.get(key)
            if hit and hit[0] > now:
                return hit[1]
        value = compute()
        with self._lock:
            if len(self._data) >= self.max_entries:
                expired = [k for k, v in self._data.items() if v[0] <= now]
                for k in expired:
                    self._data.pop(k, None)
            if len(self._data) >= self.max_entries:
                for k, _ in sorted(self._data.items(), key=lambda kv: kv[1][0])[:max(1, self.max_entries // 4)]:
                    self._data.pop(k, None)
            self._data[key] = (now + self.ttl, value)
        return value

    def invalidate(self, scope: str | None = None) -> None:
        """scope 为 None 清全部；指定 scope 只清该表在所有数据源上的缓存。"""
        with self._lock:
            if scope is None:
                self._data.clear()
                return
            target = str(scope)
            for k in [k for k in self._data if k[0] == target]:
                self._data.pop(k, None)

    def clear(self) -> None:
        self.invalidate(None)


count_cache = FilterCountCache()
