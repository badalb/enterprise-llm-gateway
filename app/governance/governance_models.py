from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from pathlib import Path

from pydantic import Field

from app.models.chat import Contract


class GovernancePolicy(Contract):
    request_capacity: int = Field(gt=0)
    requests_per_second: float = Field(gt=0, allow_inf_nan=False)
    token_capacity: int = Field(gt=0)
    tokens_per_second: float = Field(gt=0, allow_inf_nan=False)
    daily_tokens: int = Field(gt=0)
    daily_budget_usd: Decimal = Field(gt=0, allow_inf_nan=False)
    warning_threshold: Decimal = Field(gt=0, le=1)

    @classmethod
    def load(cls):
        path = Path(__file__).resolve().parents[2] / "configs/governance_policy.json"
        return cls.model_validate_json(path.read_bytes())


class Status(StrEnum):
    RESERVED = "RESERVED"
    RECONCILED = "RECONCILED"
    RELEASED = "RELEASED"
    UNRESOLVED = "UNRESOLVED"


@dataclass(frozen=True)
class Reservation:
    reservation_id: str
    request_id: str
    scope: str
    model: str
    window: date
    input_tokens: int
    output_tokens: int
    reserved_cost: Decimal
    created_at: datetime
    input_rate: Decimal
    output_rate: Decimal
    status: Status = Status.RESERVED
    actual_input: int | None = None
    actual_output: int | None = None
    actual_cost: Decimal | None = None

    @property
    def reserved_tokens(self):
        return self.input_tokens + self.output_tokens
