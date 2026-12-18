from decimal import Decimal

from app.models.registry import Model
from app.routing.routing_models import RoutingRequirements


def usage_cost(inputs: int, outputs: int, input_rate: Decimal, output_rate: Decimal) -> Decimal:
    return (inputs * input_rate + outputs * output_rate) / 1_000_000


def estimate_cost(model: Model, requirements: RoutingRequirements) -> Decimal:
    return usage_cost(
        requirements.input_tokens, requirements.max_output_tokens,
        Decimal(str(model.input_usd_per_million_tokens)),
        Decimal(str(model.output_usd_per_million_tokens)),
    )
