from collections.abc import Callable
from math import ceil, isfinite
from threading import Lock
from time import monotonic


class TokenBucket:
    def __init__(self, capacity: int, refill_rate: float, clock: Callable[[], float] = monotonic):
        if capacity <= 0 or refill_rate <= 0 or not isfinite(refill_rate):
            raise ValueError("Invalid bucket parameters")
        self.capacity = capacity
        self.refill_rate = refill_rate
        self.clock = clock
        self._last = clock()
        self._balance = capacity
        self._lock = Lock()

    def acquire(self, weight: int = 1) -> int:
        """Debit on success (0), otherwise return whole seconds until retry."""
        if not 0 < weight <= self.capacity:
            raise ValueError("Weight outside bucket capacity")
        with self._lock:
            now = self.clock()
            self._balance = min(self.capacity, self._balance + (now - self._last) * self.refill_rate)
            self._last = now
            if self._balance < weight:
                return ceil((weight - self._balance) / self.refill_rate)
            self._balance -= weight
            return 0
