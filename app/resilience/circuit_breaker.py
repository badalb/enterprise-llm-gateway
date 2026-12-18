from collections import Counter, deque
from enum import StrEnum
from threading import Lock
from time import monotonic

from app.resilience.resilience_models import ResiliencePolicy


class State(StrEnum):
    CLOSED = "CLOSED"
    OPEN = "OPEN"
    HALF_OPEN = "HALF_OPEN"


class CircuitBreaker:
    def __init__(self, policy: ResiliencePolicy, clock=monotonic):
        self.policy, self.clock = policy, clock
        self._lock = Lock()
        self._epoch = self._failures = self._probes = 0
        self.state = State.CLOSED
        self.counts = Counter()
        self.transitions = deque([(clock(), self.state)], maxlen=64)

    def _transition(self, state):
        self.counts[f"{self.state}->{state}"] += 1
        self.state = state
        self._epoch += 1
        self._failures = self._probes = 0
        self.transitions.append((self.clock(), state))

    def acquire(self):
        with self._lock:
            if self.state == State.OPEN:
                if self.clock() < self.transitions[-1][0] + self.policy.cooldown:
                    return None
                self._transition(State.HALF_OPEN)
            if self.state == State.HALF_OPEN:
                if self._probes >= self.policy.max_probes:
                    return None
                self._probes += 1
            return self._epoch, self.state

    def finish(self, ticket, success: bool | None):
        """None frees a probe without a provider health verdict."""
        with self._lock:
            if ticket[0] != self._epoch:
                return
            if self.state == State.HALF_OPEN:
                self._probes -= 1
                if success is not None:
                    self._transition(State.CLOSED if success else State.OPEN)
            elif success:
                self._failures = 0
            elif success is False:
                self._failures += 1
                if self._failures >= self.policy.failure_threshold:
                    self._transition(State.OPEN)
