from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from app.governance.governance_models import Reservation
from app.models.chat import Contract


class ResiliencePolicy(Contract):
    max_attempts: int = Field(gt=0, le=100)
    max_attempts_per_provider: int = Field(gt=0)
    initial_backoff: float = Field(ge=0, allow_inf_nan=False)
    max_backoff: float = Field(ge=0, allow_inf_nan=False)
    attempt_timeout: float = Field(gt=0, allow_inf_nan=False)
    request_deadline: float = Field(gt=0, allow_inf_nan=False)
    retryable: list[Literal["PROVIDER_UNAVAILABLE", "RATE_LIMITED"]]
    failure_threshold: int = Field(gt=0)
    cooldown: float = Field(gt=0, allow_inf_nan=False)
    max_probes: int = Field(gt=0)
    failure_domain: Literal["provider", "provider_model"]
    explicit_fallback: bool = False

    @model_validator(mode="after")
    def validate_delays(self):
        if self.initial_backoff > self.max_backoff:
            raise ValueError("Initial backoff exceeds maximum")
        return self

    @classmethod
    def load(cls):
        return cls.model_validate_json(
            (Path(__file__).resolve().parents[2] / "configs/resilience_policy.json").read_bytes()
        )


@dataclass
class Attempt:
    number: int
    reservation: Reservation  # Its unique ID doubles as the attempt ID.
    provider: str
    circuit: str
    fallback_reason: str | None
    status: str = "running"
    failure: str | None = None
    retry: bool = False
    latency_ms: float = 0

    @property
    def attempt_id(self):
        return self.reservation.reservation_id


@dataclass
class Execution:
    request_id: str
    original_model: str
    attempts: list[Attempt] = field(default_factory=list)
    skipped: dict[str, str] = field(default_factory=dict)
    latency_ms: float = 0
    status: str = "running"

    @property
    def known_cost(self):
        return sum((a.reservation.actual_cost for a in self.attempts
                    if a.reservation.actual_cost is not None), Decimal(0))

    @property
    def unresolved_cost(self):
        return sum((a.reservation.reserved_cost for a in self.attempts
                    if a.reservation.status == "UNRESOLVED"), Decimal(0))
