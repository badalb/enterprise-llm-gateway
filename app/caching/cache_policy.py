import re
from pathlib import Path

from pydantic import Field

from app.caching.cache_models import CacheScope
from app.models.chat import Contract, GatewayRequest
from app.routing.routing_models import Task

# Closed public FAQ vocabulary. Unrecognized prompts always go to the provider.
FAQ = re.compile(
    r"(what is|what are|can you explain|could you explain|define|explain|why use|"
    r"what are the benefits of|what are the risks of) (?:a |an |the )?"
    r"(semantic caching|exact caching|caching|machine learning|artificial intelligence|"
    r"ai|ml|python|redis|http|dns|photosynthesis|gravity|llm|llms|large language models?)"
    r"[?.]?", re.I
)


class CachePolicy(Contract):
    exact_enabled: bool
    semantic_enabled: bool
    ttl_seconds: float = Field(gt=0, allow_inf_nan=False)
    capacity: int = Field(gt=0)
    similarity_threshold: float = Field(gt=0, le=1)
    allowed_tasks: list[Task]

    @classmethod
    def load(cls):
        path = Path(__file__).resolve().parents[2] / "configs/cache_policy.json"
        return cls.model_validate_json(path.read_bytes())

    def intent(self, request: GatewayRequest, scope: CacheScope) -> str | None:
        if (
            request.cache_bypass or request.task not in self.allowed_tasks
            or scope.sensitive or scope.requires_fresh_data or scope.side_effects
            or request.required_capabilities or request.temperature not in (None, 0)
            or len(request.messages) != 1 or request.messages[0].role != "user"
            or not all(value and value.strip() for value in (
                scope.tenant, scope.principal, scope.policy_version, scope.authorization, scope.prompt_version,
                scope.model_version, scope.context_version, scope.response_schema,
            ))
        ):
            return None
        match = FAQ.fullmatch(request.messages[0].content)
        if not match:
            return None
        action, topic = (part.lower() for part in match.groups())
        kind = {"why use": "benefits", "what are the benefits of": "benefits",
                "what are the risks of": "risks"}.get(action, "definition")
        topic = {"ai": "artificial intelligence", "ml": "machine learning",
                 "llm": "large language model", "llms": "large language model",
                 "large language models": "large language model"}.get(topic, topic)
        return f"{kind}/{topic}"
