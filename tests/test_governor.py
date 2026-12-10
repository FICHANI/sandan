"""tests/test_governor.py — token bucket ≤8 req/s, per-host concurrency, trip.

Timing tests use wall-clock. Tolerance is generous; the lower bound is what
matters (must not be faster than the cap).
"""
from __future__ import annotations

import threading
import time

import pytest


def test_default_rate_is_8():
    from sandan.net.governor import Governor
    g = Governor(rate=8)
    assert g.rate == 8.0


def test_rejects_invalid_rate():
    from sandan.net.governor import Governor
    with pytest.raises(ValueError):
        Governor(rate=0)


def test_burst_then_rate_capped():
    from sandan.net.governor import Governor
    g = Governor(rate=8)
    # 8 burst tokens + 8 rate-limited tokens at 8/s = 1.0s minimum
    t0 = time.monotonic()
    for _ in range(16):
        g.wait_rate()
    elapsed = time.monotonic() - t0
    assert elapsed >= 0.85, f"went too fast: {elapsed:.3f}s"
    assert elapsed <= 5.0,  f"went too slow: {elapsed:.3f}s"


def test_per_host_concurrency_one():
    from sandan.net.governor import Governor
    g = Governor(rate=1000, per_host_concurrency=1)
    acquired = []
    lock = threading.Lock()

    def worker():
        with g.host_slot("h"):
            with lock:
                acquired.append(threading.get_ident())
            time.sleep(0.1)
            with lock:
                acquired.pop()

    threads = [threading.Thread(target=worker) for _ in range(3)]
    t0 = time.monotonic()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    elapsed = time.monotonic() - t0
    # Serialized: 3 * 0.1s = 0.3s. Allow generous tolerance.
    assert elapsed >= 0.25, f"was concurrent: {elapsed:.3f}s"


def test_trip_lowers_rate():
    from sandan.net.governor import Governor
    g = Governor(rate=8)
    g.trip("test")
    assert g.tripped is True
    assert g.rate == 1.0


def test_trip_idempotent():
    from sandan.net.governor import Governor
    g = Governor(rate=8)
    g.trip("first")
    g.trip("second")
    assert g.rate == 1.0


def test_events_fire_on_rate_wait():
    from sandan.net.governor import Governor
    events = []
    g = Governor(rate=2, on_event=lambda e, **kw: events.append((e, kw)))
    for _ in range(6):
        g.wait_rate()
    # 2 burst + 4 rate-limited -> at least one rate-wait event
    assert any(e == "rate-wait" for e, _ in events)


def test_event_handler_exception_is_swallowed():
    from sandan.net.governor import Governor
    def boom(e, **kw):
        raise RuntimeError("boom")
    g = Governor(rate=4, on_event=boom)
    # Should not raise
    for _ in range(6):
        g.wait_rate()