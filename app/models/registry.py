from pathlib import Path

from pydantic import Field, TypeAdapter

from app.models.chat import Contract
from app.routing.routing_models import Score, Task
from app.providers.base import ErrorCode, ProviderError

CATALOG = Path(__file__).resolve().parents[2] / "configs/models.json"


class Model(Contract):
    model: str = Field(min_length=1)
    provider: str = Field(min_length=1)
    context_window: int = Field(gt=0)
    max_output_tokens: int = Field(gt=0)
    capabilities: list[str]
    input_usd_per_million_tokens: float = Field(ge=0, allow_inf_nan=False)
    output_usd_per_million_tokens: float = Field(ge=0, allow_inf_nan=False)
    enabled: bool
    quality_scores: dict[Task, Score] = Field(default_factory=dict)
    estimated_p95_ms: int | None = Field(default=None, gt=0)


class ModelRegistry:
    def __init__(self, path: Path = CATALOG):
        entries = TypeAdapter(list[Model]).validate_json(path.read_bytes())
        self._models = {entry.model: entry for entry in entries}
        if len(entries) != len(self._models) or "auto" in self._models:
            raise ValueError("Duplicate or reserved model identifier")
        if any(m.max_output_tokens > m.context_window for m in entries):
            raise ValueError("Output limit exceeds context window")

    def all_models(self) -> list[Model]:
        return list(self._models.values())

    def enabled(self) -> list[Model]:
        return [m for m in self._models.values() if m.enabled]

    def resolve(self, name: str) -> Model:
        if name == "auto":
            raise ProviderError(ErrorCode.INVALID_REQUEST)
        model = self._models.get(name)
        if not model or not model.enabled:
            raise ProviderError(ErrorCode.MODEL_NOT_FOUND)
        return model
