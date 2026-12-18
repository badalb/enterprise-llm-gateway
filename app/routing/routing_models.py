from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

Task = Literal["classification", "summarization", "question_answering",
               "code_generation", "complex_reasoning", "general"]
Score = Annotated[float, Field(ge=0, le=1)]
Money = Annotated[Decimal, Field(strict=False, ge=0, allow_inf_nan=False)]
Capability = Annotated[str, Field(min_length=1)]


class Limits(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    required_capabilities: list[Capability]
    min_quality: Score
    max_p95_ms: int = Field(gt=0)
    max_cost_usd: Money


class RoutingRequirements(Limits):
    task: Task
    input_tokens: int = Field(ge=0)
    max_output_tokens: int = Field(gt=0)


class RoutingDecision(BaseModel):
    selected_model: str
    selected_provider: str
    task: Task
    estimated_cost_usd: Decimal
    estimated_p95_ms: int
    expected_quality: Score
    eligible: list[str]
    rejected: dict[str, list[str]]
    policy_version: str
    selection_reason: str
