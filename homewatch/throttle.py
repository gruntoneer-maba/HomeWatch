"""Login throttling: lock out an address after repeated wrong passwords."""
from __future__ import annotations

import threading
import time


class LoginThrottle:
    """Per-address failed-login counter with an increasing lockout.

    After `free_attempts` failures within `window` seconds an address is locked
    for `base_lock` seconds, doubling with each further failure up to `max_lock`.
    A successful login clears the address.
    """

    def __init__(self, free_attempts: int = 5, window: float = 900, base_lock: float = 30,
                 max_lock: float = 900, clock=time.monotonic):
        self.free_attempts = free_attempts
        self.window = window
        self.base_lock = base_lock
        self.max_lock = max_lock
        self.clock = clock
        self._lock = threading.Lock()
        self._state: dict[str, tuple[int, float, float]] = {}  # addr -> (fails, first_fail, locked_until)

    def retry_after(self, addr: str) -> float:
        """Seconds this address must wait before trying again (0 = may try now)."""
        now = self.clock()
        with self._lock:
            fails, first, until = self._state.get(addr, (0, now, 0.0))
            return max(0.0, until - now)

    def failed(self, addr: str) -> float:
        """Record a wrong password; returns the lockout now in force (seconds)."""
        now = self.clock()
        with self._lock:
            fails, first, until = self._state.get(addr, (0, now, 0.0))
            if now - first > self.window and until <= now:
                fails, first = 0, now
            fails += 1
            lock = 0.0
            if fails >= self.free_attempts:
                lock = min(self.max_lock, self.base_lock * 2 ** (fails - self.free_attempts))
                until = now + lock
            self._state[addr] = (fails, first, until)
            if len(self._state) > 10_000:  # don't grow without bound
                self._state = {a: s for a, s in self._state.items() if s[2] > now}
            return lock

    def succeeded(self, addr: str) -> None:
        with self._lock:
            self._state.pop(addr, None)
