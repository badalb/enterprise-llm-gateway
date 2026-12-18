from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.caching.cache_models import CacheStatus
from app.routing.routing_models import Capability, Money, Score, Task


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Message(Contract):
    role: Literal["system", "user", "assistant"]
    content: str = Field(min_length=1)


class GatewayRequest(Contract):
    cache_bypass: bool = False
    model: str = Field(min_length=1)
    task: Task | None = None
    required_capabilities: list[Capability] = Field(default_factory=list)
    max_p95_ms: int | None = Field(default=None, gt=0)
    max_cost_usd: Money | None = None
    min_quality: Score | None = None
    messages: list[Message] = Field(min_length=1, max_length=64)
    temperature: float | None = Field(default=None, ge=0, le=2)
    max_output_tokens: int = Field(default=128, gt=0)

    def simulated_input_tokens(self) -> int:
        return sum(len(message.content.split()) for message in self.messages)


class Usage(Contract):
    source: Literal["simulated", "unknown", "provider", "cache"] = "unknown"
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)


class Completion(Contract):
    text: str
    finish_reason: Literal["stop", "length"]
    usage: Usage


class GatewayResponse(Completion):
    attempts: int = Field(ge=0)
    fallback_used: bool
    known_cost_usd: Money
    accounting_complete: bool
    cache_status: CacheStatus
    cache_lookup_ms: float = Field(ge=0)
    request_latency_ms: float = Field(ge=0)
    request_id: str
    model: str
    provider: str
    latency_ms: float = Field(ge=0)
