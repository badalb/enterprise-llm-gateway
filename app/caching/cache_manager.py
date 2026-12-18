from collections.abc import Callable
from decimal import Decimal
from threading import Lock
from time import monotonic, perf_counter

from app.caching.cache_key import cache_key
from app.caching.cache_metrics import CacheMetrics
from app.caching.cache_models import CacheScope, CacheStatus, Entry, Query
from app.caching.cache_policy import CachePolicy
from app.caching.embedding_provider import EmbeddingProvider, MockEmbeddingProvider
from app.caching.exact_cache import ExactCache
from app.caching.semantic_cache import nearest
from app.observability.tracing import span
from app.models.chat import Completion, GatewayRequest


class CacheManager:
    def __init__(self, policy: CachePolicy, clock: Callable[[], float] = monotonic,
                 embeddings: EmbeddingProvider | None = None):
        self.policy = policy
        self.clock = clock
        self.embeddings = embeddings or MockEmbeddingProvider()
        self.metrics = CacheMetrics()
        self.store = ExactCache(policy.capacity, self.metrics)
        self.lock = Lock()

    def lookup(self, request: GatewayRequest, scope: CacheScope, cost: Decimal):
        start = perf_counter()
        with self.lock:
            metrics, policy = self.metrics, self.policy
            metrics.total_requests += 1
            intent = policy.intent(request, scope)
            if not intent or not (policy.exact_enabled or policy.semantic_enabled):
                metrics.bypasses += 1
                return CacheStatus.BYPASS, None, None, 0.0

            key = cache_key(request, scope)
            self.store.expire(self.clock())
            entries = self.store.entries
            hit = None
            if policy.exact_enabled:
                with span("cache.exact"):
                    hit = entries.get(key)
            query = Query(key, "", intent, ())
            if hit:
                status = CacheStatus.EXACT_HIT
                metrics.exact_hits += 1
            else:
                if policy.semantic_enabled:
                    with span("cache.semantic"):
                        query = self._semantic_query(request, scope, key, intent)
                        hit = nearest(query, entries.values(), policy.similarity_threshold)
                if hit:
                    status = CacheStatus.SEMANTIC_HIT
                    metrics.semantic_hits += 1
                else:
                    status = CacheStatus.MISS
                    metrics.misses += 1
            if hit:
                entries.move_to_end(hit.query.key)
                metrics.estimated_savings_usd += cost
            elapsed = (perf_counter() - start) * 1000
            metrics.lookup_ms += elapsed
            return status, query, hit, elapsed

    def query_for_store(self, request: GatewayRequest, scope: CacheScope) -> Query | None:
        """Build a fallback key without recording another cache lookup."""
        intent = self.policy.intent(request, scope)
        if not intent or not (self.policy.exact_enabled or self.policy.semantic_enabled):
            return None
        key = cache_key(request, scope)
        if not self.policy.semantic_enabled:
            return Query(key, "", intent, ())
        return self._semantic_query(request, scope, key, intent)

    def _semantic_query(self, request, scope, key, intent):
        return Query(key, cache_key(request, scope, semantic=True), intent,
                     self.embeddings.embed(request.messages[-1].content))

    def save(self, query: Query | None, result: Completion):
        if query is None or result.finish_reason != "stop" or not result.text.strip():
            return
        with self.lock:
            now = self.clock()
            self.store.expire(now)
            self.store.put(Entry(query, result.text, now + self.policy.ttl_seconds))
