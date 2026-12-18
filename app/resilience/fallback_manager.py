from app.models.chat import GatewayRequest
from app.models.registry import ModelRegistry
from app.routing.model_router import ModelRouter
from app.routing.routing_models import RoutingDecision


def candidates(request: GatewayRequest, decision: RoutingDecision, models: ModelRegistry,
               router: ModelRouter, explicit_fallback: bool):
    primary = decision.selected_model
    if request.model != "auto" and not explicit_fallback:
        yield primary
        return
    if request.model != "auto":
        decision = router.route(request.model_copy(update={"model": "auto"}), models)
    alternatives = [name for name in decision.eligible if name != primary]
    # Stable ordering preserves the Phase 2 ranking within each group.
    ordered = sorted(alternatives, key=lambda name: models.resolve(name).provider == decision.selected_provider)
    yield primary
    yield from ordered
