from collections import Counter, deque
from math import ceil

from app.observability.usage import usage_report


def ratio(n, d):
    return n / d if d else None


def percentiles(values):
    ordered = sorted(values)
    return {f"p{p}": round(ordered[ceil(len(ordered) * p / 100) - 1], 3) if ordered else None
            for p in (50, 95, 99)}


class GatewayMetrics:
    """Per-process counters. Dimensions are fixed names, states and configured models."""

    def __init__(self):
        self.requests = self.successes = self.denials = self.route_failures = 0
        self.routes = Counter()
        self.jobs = Counter()
        self.latencies = deque(maxlen=1024)
        self.waits = deque(maxlen=1024)

    def finish(self, success, elapsed):
        self.requests += 1
        self.successes += int(success)
        self.latencies.append(elapsed * 1000)

    def snapshot(self, app):
        services = list(app.state.gateways.values())
        cache = [g.cache.metrics for g in services]
        resilience = [g.executor.metrics for g in services]
        jobs = getattr(app.state, "jobs", None)
        attempts = sum(m.attempts for m in resilience)
        retries = sum(m.retries for m in resilience)
        fallbacks = sum(m.fallbacks for m in resilience)
        hits = sum(m.provider_invocations_avoided for m in cache)
        return {
            "requests": self.requests, "successes": self.successes,
            "success_rate": ratio(self.successes, self.requests),
            "latency_ms": percentiles(self.latencies),
            "routes": dict(self.routes), "routing_failures": self.route_failures,
            "cache": {**{k: sum(getattr(m, k) for m in cache)
                         for k in ("exact_hits", "semantic_hits", "misses", "bypasses")},
                      "hit_rate": ratio(hits, sum(m.eligible_requests for m in cache))},
            "attempts": attempts, "retries": retries, "retry_rate": ratio(retries, attempts),
            "fallback_successes": fallbacks,
            "fallback_rate": ratio(fallbacks, sum(m.successful_executions for m in resilience)),
            "circuit_transitions": dict(sum((b.counts for g in services
                                             for b in g.executor.breakers()), Counter())),
            "usage": usage_report(services),
            "rejections": dict(sum((g.governance.metrics.rejections for g in services), Counter())),
            "security_denials": self.denials,
            "concurrency": app.state.concurrency.utilization(),
            "queue_depth": len(jobs.queue.pending) if jobs else 0,
            "queue_wait_ms": percentiles(self.waits), "jobs": dict(self.jobs),
        }
