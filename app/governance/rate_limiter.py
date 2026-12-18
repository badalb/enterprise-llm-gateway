from time import monotonic

from app.governance.governance_models import GovernancePolicy
from app.governance.token_bucket import TokenBucket
from app.providers.base import ErrorCode, ProviderError


class RateLimiter:
    def __init__(self, policy: GovernancePolicy, clock=monotonic):
        self.requests = TokenBucket(policy.request_capacity, policy.requests_per_second, clock)
        self.tokens = TokenBucket(policy.token_capacity, policy.tokens_per_second, clock)

    def incoming(self):
        if wait := self.requests.acquire():
            raise ProviderError(ErrorCode.REQUEST_RATE_LIMITED, wait)

    def generation(self, weight: int):
        if weight > self.tokens.capacity:
            raise ProviderError(ErrorCode.REQUEST_EXCEEDS_TOKEN_CAPACITY)
        if wait := self.tokens.acquire(weight):
            raise ProviderError(ErrorCode.TOKEN_RATE_LIMITED, wait)
