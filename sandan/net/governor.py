"""
Owner: net/governor.py. Axioms: A6 (slow is fast), A7 (attempts cost points).

- Global rate cap: ≤ cfg["rate"] requests/second.
- Per-host concurrency: cfg["per_host_concurrency"] (spec §7: 1).
- `wait_rate()` blocks until a token is available; consumes exactly one.
- `host_slot(host)` context manager holds the per-host semaphore.
- `trip(reason)` lowers the local rate to 1 req/s.
- `on_event` callback receives ("rate-wait", "retry", "trip") events. The
  caller (net/client.py, net/baseline.py) decides whether to surface them as
  acts. The governor never writes storage.
"""

from __future__ import annotations

import threading
import time


class GovernorTrip(Exception):
    """Raised only when the governor cannot proceed; caller should pause."""


class Governor:
    def __init__(self, rate: int = 8, *, per_host_concurrency: int = 1,
                 on_event=None):
        if not isinstance(rate, int) or rate < 1:
            raise ValueError(f"rate must be int >= 1, got {rate!r}")
        self._rate = float(rate)
        self._burst = float(rate)
        self._tokens = float(rate)
        self._last_refill = time.monotonic()
        self._rate_lock = threading.Lock()
        self._per_host = max(1, int(per_host_concurrency))
        self._host_sems: dict[str, threading.Semaphore] = {}
        self._host_guard = threading.Lock()
        self._on_event = on_event
        self._tripped = False

    @property
    def rate(self) -> float:
        return self._rate

    @property
    def per_host_concurrency(self) -> int:
        return self._per_host

    @property
    def tripped(self) -> bool:
        return self._tripped

    # -- host concurrency ------------------------------------------------
    def host_slot(self, host: str) -> "_HostSlot":
        return _HostSlot(self, (host or "").lower())

    def _get_host_sem(self, host_key: str) -> threading.Semaphore:
        with self._host_guard:
            sem = self._host_sems.get(host_key)
            if sem is None:
                sem = threading.Semaphore(self._per_host)
                self._host_sems[host_key] = sem
            return sem

    # -- rate -----------------------------------------------------------
    def wait_rate(self) -> None:
        """Block until a token is available; consume exactly one."""
        while True:
            with self._rate_lock:
                now = time.monotonic()
                elapsed = now - self._last_refill
                self._tokens = min(
                    self._burst, self._tokens + elapsed * self._rate
                )
                self._last_refill = now
                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    return
                needed = 1.0 - self._tokens
                sleep_for = needed / self._rate
            self._emit("rate-wait", seconds=round(sleep_for, 4),
                       rate=self._rate)
            time.sleep(sleep_for)

    # -- trip (spec §7 fallback) ----------------------------------------
    def trip(self, reason: str) -> None:
        with self._rate_lock:
            if self._tripped:
                return
            self._tripped = True
            self._rate = 1.0
            self._burst = 1.0
            self._tokens = min(self._tokens, 1.0)
        self._emit("trip", reason=reason, new_rate=self._rate)

    # -- events ----------------------------------------------------------
    def _emit(self, event: str, **kwargs) -> None:
        if self._on_event is None:
            return
        try:
            self._on_event(event, **kwargs)
        except Exception:
            pass


class _HostSlot:
    """Context manager: hold one slot for `host` for the enclosed block."""

    __slots__ = ("_gov", "_host", "_sem")

    def __init__(self, governor: Governor, host_key: str):
        self._gov = governor
        self._host = host_key
        self._sem: threading.Semaphore | None = None

    def __enter__(self):
        self._sem = self._gov._get_host_sem(self._host)
        self._sem.acquire()
        return self

    def __exit__(self, *exc):
        if self._sem is not None:
            self._sem.release()
            self._sem = None
        return False