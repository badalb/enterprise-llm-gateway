from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from math import ceil
from uuid import uuid4

from app.governance.budget_manager import Budget
from app.governance.governance_metrics import GovernanceMetrics
from app.governance.governance_models import GovernancePolicy, Reservation, Status
from app.governance.quota_manager import TokenQuota
from app.governance.rate_limiter import RateLimiter
from app.models.chat import GatewayRequest, Usage
from app.models.registry import Model
from app.providers.base import ErrorCode, ProviderError
from app.routing.cost_estimator import usage_cost


class ReservationManager:
    """Ledger operations run under the owning GovernanceService lock."""

    def __init__(self, policy: GovernancePolicy, metrics: GovernanceMetrics, scope: str):
        self.scope = scope
        self.policy = policy
        self.metrics = metrics
        self.windows: dict[date, tuple[TokenQuota, Budget]] = {}
        self.records: dict[str, Reservation] = {}

    def window(self, day: date):
        if day not in self.windows:
            self.windows[day] = (
                TokenQuota(self.policy.daily_tokens),
                Budget(self.policy.daily_budget_usd, self.policy.warning_threshold),
            )
        return self.windows[day]

    def reserve(self, request_id: str, request: GatewayRequest, model: Model,
                now: datetime, limiter: RateLimiter) -> Reservation:
        inputs, outputs = request.simulated_input_tokens(), request.max_output_tokens
        rates = (Decimal(str(model.input_usd_per_million_tokens)),
                 Decimal(str(model.output_usd_per_million_tokens)))
        cost = usage_cost(inputs, outputs, *rates)
        record = Reservation(str(uuid4()), request_id, self.scope, model.model,
                             now.date(), inputs, outputs, cost, now, *rates)
        quota, budget = self.window(record.window)
        reset = datetime.combine(now.date() + timedelta(days=1), datetime.min.time(), UTC)
        wait = ceil((reset - now).total_seconds())
        if record.reserved_tokens > quota.available:
            raise ProviderError(ErrorCode.TOKEN_QUOTA_EXCEEDED,
                                wait if record.reserved_tokens <= quota.total else None)
        if cost > budget.available:
            raise ProviderError(ErrorCode.BUDGET_EXCEEDED, wait if cost <= budget.total else None)

        # Last fallible admission check. No daily balances change on rejection.
        limiter.generation(record.reserved_tokens)
        quota.reserved += record.reserved_tokens
        budget.reserved += cost
        self.records[record.reservation_id] = record
        self.metrics.estimated_tokens += record.reserved_tokens
        self.metrics.estimated_cost += cost
        return record

    def settle(self, key: str, usage: Usage | None, *, release: bool = False) -> Reservation:
        record = self.records[key]
        known = (usage is not None and usage.source in ("simulated", "provider")
                 and usage.input_tokens is not None and usage.output_tokens is not None)
        target = Status.RELEASED if release else Status.RECONCILED if known else Status.UNRESOLVED
        if record.status == target:
            if known and (record.actual_input, record.actual_output) != (usage.input_tokens, usage.output_tokens):
                raise ValueError("Conflicting usage")
            return record
        if record.status != Status.RESERVED and not (
            record.status == Status.UNRESOLVED and target == Status.RECONCILED
        ):
            raise ValueError("Invalid reservation transition")

        metrics = self.metrics
        quota, budget = self.window(record.window)
        updated = replace(record, status=target)
        if target == Status.UNRESOLVED:
            metrics.unresolved += 1
        else:
            quota.reserved -= record.reserved_tokens
            budget.reserved -= record.reserved_cost
            if known:
                tokens = usage.input_tokens + usage.output_tokens
                cost = usage_cost(usage.input_tokens, usage.output_tokens,
                                  record.input_rate, record.output_rate)
                updated = replace(updated, actual_input=usage.input_tokens,
                                  actual_output=usage.output_tokens, actual_cost=cost)
                quota.consumed += tokens
                budget.consumed += cost
                metrics.actual_tokens += tokens
                if usage.source == "simulated":
                    metrics.simulated_tokens += tokens
                metrics.actual_cost += cost
                metrics.token_overage += max(0, tokens - record.reserved_tokens)
                metrics.cost_overage += max(Decimal(0), cost - record.reserved_cost)
                if record.status == Status.UNRESOLVED:
                    metrics.unresolved -= 1
        self.records[key] = updated
        return updated
