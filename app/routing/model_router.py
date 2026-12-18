from app.models.chat import GatewayRequest
from app.models.registry import ModelRegistry
from app.providers.base import ErrorCode, ProviderError
from app.routing.cost_estimator import estimate_cost
from app.routing.eligibility_filter import rejection_reasons
from app.routing.routing_models import RoutingDecision
from app.routing.routing_policy import RoutingPolicy


class RoutingFailure(ProviderError):
    def __init__(self, code: ErrorCode, rejected: dict[str, list[str]]):
        super().__init__(code)
        self.rejected = rejected


class ModelRouter:
    def __init__(self, policy: RoutingPolicy):
        self.policy = policy

    def route(self, request: GatewayRequest, models: ModelRegistry) -> RoutingDecision:
        req = self.policy.requirements(request)
        auto = request.model == "auto"
        candidates = models.all_models() if auto else [models.resolve(request.model)]
        rejected = {}
        ranked = []
        for model in candidates:
            cost = estimate_cost(model, req)
            reasons = rejection_reasons(model, req, cost)
            if reasons:
                rejected[model.model] = reasons
                continue
            quality = model.quality_scores[req.task]
            ranked.append((cost, -quality, model.estimated_p95_ms, model.model, model.provider))

        if not ranked:
            code = ErrorCode.NO_ELIGIBLE_MODEL
            if not auto and any(
                reason.startswith(("missing capability:", "context window", "output limit"))
                for reason in rejected[request.model]
            ):
                code = ErrorCode.INVALID_REQUEST
            raise RoutingFailure(code, rejected)

        ranked.sort()
        cost, negative_quality, latency, name, provider = ranked[0]
        return RoutingDecision(
            selected_model=name, selected_provider=provider, task=req.task,
            estimated_cost_usd=cost, estimated_p95_ms=latency, expected_quality=-negative_quality,
            eligible=[entry[3] for entry in ranked], rejected=rejected,
            policy_version=self.policy.version,
            selection_reason="lowest cost, then highest quality, lowest P95 and model ID"
            if auto else "explicit model meets policy",
        )
