from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from threading import Lock
from time import monotonic

from app.governance.governance_metrics import GovernanceMetrics
from app.governance.governance_models import GovernancePolicy
from app.governance.rate_limiter import RateLimiter
from app.governance.reservation_manager import ReservationManager
from app.models.chat import GatewayRequest, Usage
from app.models.registry import Model
from app.providers.base import ProviderError


def utc_now():
    return datetime.now(UTC)


class GovernanceService:
    def __init__(self, policy: GovernancePolicy, clock=monotonic, wall_clock=utc_now, *, scope="local-dev"):
        self.policy = policy
        self._lock = Lock()
        self._now = wall_clock
        self._limiter = RateLimiter(policy, clock)
        self.metrics = GovernanceMetrics()
        self._ledger = ReservationManager(policy, self.metrics, scope)

    def incoming(self):
        with self._lock:
            try:
                self._limiter.incoming()
            except ProviderError as exc:
                self.metrics.rejections[exc.code] += 1
                raise

    def cache_hit(self, request: GatewayRequest, cost: Decimal):
        with self._lock:
            self.metrics.admitted += 1
            self.metrics.cache_hits += 1
            self.metrics.saved_tokens += request.simulated_input_tokens() + request.max_output_tokens
            self.metrics.saved_cost += cost

    def reserve(self, request_id: str, request: GatewayRequest, model: Model, *, internal=False):
        with self._lock:
            try:
                record = self._ledger.reserve(request_id, request, model,
                                              self._now().astimezone(UTC), self._limiter)
            except ProviderError as exc:
                self.metrics.rejections[exc.code] += 1
                raise
            if not internal:
                self.metrics.admitted += 1
            return record

    def reconcile(self, reservation_id: str, usage: Usage | None):
        with self._lock:
            return self._ledger.settle(reservation_id, usage)

    def release(self, reservation_id: str):
        with self._lock:
            return self._ledger.settle(reservation_id, None, release=True)

    def balances(self, day: date | None = None):
        with self._lock:
            quota, budget = self._ledger.window(day or self._now().astimezone(UTC).date())
            return replace(quota), replace(budget)

    def reservations(self):
        with self._lock:
            return tuple(self._ledger.records.values())
