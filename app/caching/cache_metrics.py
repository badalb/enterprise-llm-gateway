from dataclasses import dataclass
from decimal import Decimal


@dataclass
class CacheMetrics:
    total_requests: int = 0
    exact_hits: int = 0
    semantic_hits: int = 0
    misses: int = 0
    bypasses: int = 0
    expirations: int = 0
    evictions: int = 0
    estimated_savings_usd: Decimal = Decimal(0)
    lookup_ms: float = 0

    @property
    def provider_invocations_avoided(self):
        return self.exact_hits + self.semantic_hits

    @property
    def eligible_requests(self):
        return self.provider_invocations_avoided + self.misses

    @property
    def hit_rate(self):
        return self.provider_invocations_avoided / self.eligible_requests if self.eligible_requests else 0

    @property
    def mean_lookup_ms(self):
        return self.lookup_ms / self.eligible_requests if self.eligible_requests else 0
