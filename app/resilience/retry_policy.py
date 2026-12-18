from random import random

from app.resilience.resilience_models import ResiliencePolicy


def retry_delay(policy: ResiliencePolicy, failures: int, retry_after=None, rng=random) -> float:
    cap = min(policy.max_backoff, policy.initial_backoff * 2 ** (failures - 1))
    return max(retry_after or 0, cap * rng())
