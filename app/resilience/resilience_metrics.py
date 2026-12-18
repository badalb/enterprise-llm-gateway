from collections import Counter, deque
from dataclasses import dataclass, field

from app.resilience.resilience_models import Execution


@dataclass
class ResilienceMetrics:
    recent: deque[Execution] = field(default_factory=lambda: deque(maxlen=100))
    failures: Counter = field(default_factory=Counter)
    successful_executions: int = 0
    attempts: int = 0
    retries: int = 0
    fallbacks: int = 0
    circuit_skips: int = 0
