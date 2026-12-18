from contextlib import nullcontext
from dataclasses import replace
from decimal import Decimal
from uuid import uuid4

from app.caching.cache_manager import CacheManager
from app.caching.cache_models import CacheScope
from app.caching.cache_policy import CachePolicy
from app.governance.governance_models import GovernancePolicy
from app.governance.governance_service import GovernanceService
from app.models.chat import Completion, GatewayRequest, GatewayResponse, Usage
from app.models.registry import ModelRegistry
from app.observability.tracing import current, request_id as active_id, span
from app.providers.base import ProviderError, ProviderRegistry
from app.resilience.resilience_models import ResiliencePolicy
from app.resilience.resilient_executor import ResilientExecutor
from app.routing.model_router import ModelRouter
from app.routing.routing_policy import RoutingPolicy
from app.security.tenant_context import TenantContext
from app.security.tenant_registry import TenantRegistry


class GatewayService:
    def __init__(self, models: ModelRegistry, providers: ProviderRegistry):
        self.concurrency = None
        self.context: TenantContext | None = None
        self.registry: TenantRegistry | None = None
        self.allow_fallback = True
        self.executor = ResilientExecutor(ResiliencePolicy.load())
        self.governance = GovernanceService(GovernancePolicy.load())
        self.cache = CacheManager(CachePolicy.load())
        self.router = ModelRouter(RoutingPolicy.load())
        self.models = models
        self.providers = providers

    def check_access(self):
        if self.registry:
            self.registry.current(self.context)

    def submit(self, request: GatewayRequest):
        self.check_access()
        with span("request.admission"):
            self.governance.incoming()
        if request.model != "auto":
            with span("authorization.model"):
                self.models.resolve(request.model)

    async def complete(self, request: GatewayRequest, *, scope: CacheScope = CacheScope(),
                       submitted: bool = False) -> GatewayResponse:
        started = self.executor.clock()
        if not submitted:
            self.submit(request)
        if self.context:
            ctx = self.context
            scope = replace(scope, tenant=ctx.tenant, authorization=ctx.scope,
                            principal=ctx.principal, policy_version=ctx.policy_version)
        deadline = started + self.executor.policy.request_deadline
        permit = (self.concurrency.request(self.context.tenant, self.executor.remaining(deadline))
                  if self.concurrency else nullcontext())
        async with permit:
            self.check_access()
            self.executor.remaining(started + self.executor.policy.request_deadline)
            return await self._execute(request, scope, started)

    async def _execute(self, request, scope, started):
        request_id = active_id.get() or str(uuid4())
        observer = current.get()
        with span("model.routing") as routing:
            try:
                decision = self.router.route(request, self.models)
            except ProviderError:
                if observer:
                    observer.metrics.route_failures += 1
                raise
            routing.set_attribute("model", decision.selected_model)
            if observer:
                observer.metrics.routes[decision.selected_model] += 1
        resolved = request.model_copy(update={"model": decision.selected_model, "task": decision.task})
        scope = replace(scope, provider=decision.selected_provider)
        with span("cache.lookup") as lookup:
            status, query, hit, lookup_ms = self.cache.lookup(resolved, scope, decision.estimated_cost_usd)
            lookup.set_attribute("cache.status", status.value)
        self.executor.remaining(started + self.executor.policy.request_deadline)
        provider_ms = 0.0
        actual_model, provider = decision.selected_model, decision.selected_provider
        attempts, known_cost, complete = 0, Decimal(0), True
        if hit:
            self.governance.cache_hit(resolved, decision.estimated_cost_usd)
            result = Completion(text=hit.text, finish_reason="stop", usage=Usage(
                source="cache", input_tokens=0, output_tokens=0,
            ))
        else:
            result, trace = await self.executor.execute(
                self, request, decision, request_id, started,
                allow_replay=not scope.side_effects and "tool_calling" not in request.required_capabilities,
            )
            attempts = len(trace.attempts)
            final = trace.attempts[-1]
            actual_model, provider = final.reservation.model, final.provider
            provider_ms = final.latency_ms
            known_cost = trace.known_cost
            complete = all(a.reservation.actual_cost is not None for a in trace.attempts)
            if actual_model != decision.selected_model and query is not None:
                resolved = resolved.model_copy(update={"model": actual_model})
                query = self.cache.query_for_store(resolved, replace(scope, provider=provider))

        response = GatewayResponse(
            request_id=request_id, model=actual_model, provider=provider,
            attempts=attempts, fallback_used=actual_model != decision.selected_model,
            known_cost_usd=known_cost, accounting_complete=complete,
            latency_ms=provider_ms, cache_status=status, cache_lookup_ms=lookup_ms,
            request_latency_ms=0, **result.model_dump(),
        )
        if not hit:
            self.cache.save(query, result)
        response.request_latency_ms = (self.executor.clock() - started) * 1000
        return response
