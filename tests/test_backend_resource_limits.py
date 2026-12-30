"""缓存、流式备份、长期账期和媒体进程回归。"""
from contextlib import closing
import sqlite3
import subprocess
import sys
from threading import Event, Thread

import pytest

from core.media_process import media_process
from core.payment_ledger import Bill, Binding, CollectionView, CUTOVER, HISTORY, Ledger
from database import fallback_backup
from database.query_cache import FilterCountCache


@pytest.mark.parametrize("scope", ["ledger", None])
def test_inflight_count_cannot_restore_invalidated_value(scope):
    cache = FilterCountCache()
    entered, release = Event(), Event()

    def slow_count():
        entered.set()
        assert release.wait(3)
        return 4

    thread = Thread(target=cache.get_or_compute, args=("ledger", "all", slow_count, ()))
    thread.start()
    try:
        assert entered.wait(3)
        cache.invalidate(scope)
        assert cache.get_or_compute("ledger", "all", lambda: 5, ()) == 5
    finally:
        release.set()
        thread.join(3)
    assert not thread.is_alive()
    assert cache.get_or_compute("ledger", "all", lambda: 6, ()) == 5


def test_backup_streams_bounded_batches():
    class Stream:
        description = [("id",), ("extra",)]
        offset = 0
        closed = False

        def fetchmany(self, size):
            assert size <= 1000
            start = self.offset
            self.offset = min(2501, start + size)
            return [(i, "extra") for i in range(start, self.offset)]

        def close(self):
            self.closed = True

    class Remote:
        def stream_query(self, sql):
            return stream

    stream = Stream()
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE target(id INTEGER)")
        assert fallback_backup._stage_table(db, Remote(), "target") == ("target", '"id"', 2501)
        assert stream.closed
        assert db.execute("SELECT count(*) FROM stage_target").fetchone() == (2501,)
        assert db.execute("SELECT count(*) FROM target").fetchone() == (0,)


def test_carry_forward_stops_after_first_bill():
    desk = Binding(3, "甲", "V", "N", "C", "", "", "", "", {HISTORY[-1]: "买断"})
    assert CollectionView(Ledger([desk])).payment(desk, "2227-01") == "买断"
    bill = Bill("1", "C", "甲", "N", 1, "1", False, "10", "11")
    view = CollectionView(Ledger([desk]).synced("2027-06", [bill]))
    assert view.payment(desk, CUTOVER) == "买断"
    assert view.payment(desk, "2027-06") == "已付"
    assert view.payment(desk, "2227-01") == "待同步"


@pytest.mark.parametrize("cancel, expected", [(True, InterruptedError), (False, subprocess.TimeoutExpired)])
def test_silent_process_is_reaped(cancel, expected):
    with pytest.raises(expected):
        with media_process([sys.executable, "-B", "-c", "import time; time.sleep(6)"],
                           lambda: cancel, timeout=0.3, stdout=subprocess.PIPE) as proc:
            proc.stdout.read()
    assert proc.poll() is not None and proc.stdout.closed
