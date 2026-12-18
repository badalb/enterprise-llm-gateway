from dataclasses import dataclass
from enum import StrEnum


class CacheStatus(StrEnum):
    EXACT_HIT = "EXACT_HIT"
    SEMANTIC_HIT = "SEMANTIC_HIT"
    MISS = "MISS"
    BYPASS = "BYPASS"


@dataclass(frozen=True)
class CacheScope:
    provider: str = "local-adapter"
    tenant: str = "local-dev"
    principal: str = "local"
    policy_version: str = "v1"
    authorization: str = "public-demo"
    model_version: str = "mock-v1"
    prompt_version: str = "prompt-v1"
    context_version: str = "no-context"
    response_schema: str = "plain-text-v1"
    sensitive: bool = False
    requires_fresh_data: bool = False
    side_effects: bool = False


@dataclass(frozen=True)
class Query:
    key: str
    partition: str
    intent: str
    vector: tuple[float, ...]


@dataclass(frozen=True)
class Entry:
    query: Query
    text: str
    expires: float
