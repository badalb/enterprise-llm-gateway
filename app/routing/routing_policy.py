from pathlib import Path
from typing import get_args

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.chat import GatewayRequest
from app.routing.routing_models import Limits, RoutingRequirements, Task
from app.routing.task_classifier import classify


class RoutingPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: str = Field(min_length=1)
    tasks: dict[Task, Limits]

    @field_validator("tasks")
    @classmethod
    def complete_catalog(cls, tasks):
        if set(tasks) != set(get_args(Task)):
            raise ValueError("Every task requires a policy")
        return tasks

    @classmethod
    def load(cls, path: Path = Path(__file__).resolve().parents[2] / "configs/routing_policy.json"):
        return cls.model_validate_json(path.read_bytes())

    def requirements(self, request: GatewayRequest) -> RoutingRequirements:
        task = classify(request)
        rule = self.tasks[task]
        capabilities = {"chat", *rule.required_capabilities, *request.required_capabilities}
        if request.temperature is not None:
            capabilities.add("temperature")
        cost = rule.max_cost_usd
        if request.max_cost_usd is not None:
            cost = min(cost, request.max_cost_usd)
        return RoutingRequirements(
            task=task, required_capabilities=sorted(capabilities),
            input_tokens=request.simulated_input_tokens(), max_output_tokens=request.max_output_tokens,
            min_quality=max(rule.min_quality, request.min_quality or 0),
            max_p95_ms=min(rule.max_p95_ms, request.max_p95_ms or rule.max_p95_ms),
            max_cost_usd=cost,
        )
