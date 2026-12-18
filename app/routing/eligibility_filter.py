from decimal import Decimal

from app.models.registry import Model
from app.routing.routing_models import RoutingRequirements


def rejection_reasons(model: Model, req: RoutingRequirements, cost: Decimal) -> list[str]:
    reasons = []
    if not model.enabled:
        reasons.append("disabled")
    for capability in req.required_capabilities:
        if capability not in model.capabilities:
            reasons.append(f"missing capability: {capability}")
    if req.max_output_tokens > model.max_output_tokens:
        reasons.append("output limit")
    if req.input_tokens + req.max_output_tokens > model.context_window:
        reasons.append("context window")
    quality = model.quality_scores.get(req.task)
    if quality is None:
        reasons.append("missing quality")
    elif quality < req.min_quality:
        reasons.append("quality")
    if model.estimated_p95_ms is None:
        reasons.append("missing latency")
    elif model.estimated_p95_ms > req.max_p95_ms:
        reasons.append("latency")
    if cost > req.max_cost_usd:
        reasons.append("cost")
    return reasons
