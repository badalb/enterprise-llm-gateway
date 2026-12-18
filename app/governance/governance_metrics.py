from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal


@dataclass
class GovernanceMetrics:
    admitted: int = 0
    rejections: Counter = field(default_factory=Counter)
    estimated_tokens: int = 0
    simulated_tokens: int = 0
    actual_tokens: int = 0
    estimated_cost: Decimal = Decimal(0)
    actual_cost: Decimal = Decimal(0)
    unresolved: int = 0
    token_overage: int = 0
    cost_overage: Decimal = Decimal(0)
    cache_hits: int = 0
    saved_tokens: int = 0
    saved_cost: Decimal = Decimal(0)

    @property
    def rejected(self):
        return sum(self.rejections.values())
