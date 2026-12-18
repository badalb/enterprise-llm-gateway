import os
import asyncio
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest

from app.gateway.service import GatewayService
from app.governance.governance_models import GovernancePolicy
from app.governance.governance_service import GovernanceService
from app.models.chat import GatewayRequest, Usage
from app.models.registry import ModelRegistry
from app.providers.base import ErrorCode as Code, ProviderError, ProviderRegistry
from app.providers.mock import MockAnthropicProvider, MockLocalProvider, MockOpenAIProvider
from app.resilience.circuit_breaker import CircuitBreaker, State
from app.resilience.resilience_models import ResiliencePolicy
from app.resilience.resilient_executor import ResilientExecutor
from app.resilience.retry_policy import retry_delay

pytestmark = pytest.mark.anyio
KNOWN = Usage(source="simulated", input_tokens=2, output_tokens=1)


@pytest.fixture
def anyio_backend():
    return "asyncio"


def failure(code=Code.PROVIDER_UNAVAILABLE, **kw):
    return ProviderError(code, **kw)


def request(text="Hello world", model="auto", **options):
    return GatewayRequest(model=model, messages=[{"role": "user", "content": text}], **options)


class Clock:
    now = 0

    def __init__(self):
        self.waits = []

    def __call__(self):
        return self.now

    async def sleep(self, delay):
        self.waits.append(delay)
        self.now += delay


@pytest.fixture
def setup():
    def build(local=(), medium=(), large=(), limits=None, **options):
        providers = ProviderRegistry()
        adapters = MockLocalProvider(local), MockOpenAIProvider(medium), MockAnthropicProvider(large)
        for adapter in adapters:
            providers.register(adapter)
        gateway = GatewayService(ModelRegistry(), providers)
        clock = Clock()
        policy = ResiliencePolicy.load().model_copy(update=options)
        gateway.executor = ResilientExecutor(policy, clock, clock.sleep, lambda: 0.5)
        gateway.governance = GovernanceService(GovernancePolicy.load().model_copy(update=limits or {}), clock)
        return gateway, clock, adapters
    return build


def test_jitter():
    p = ResiliencePolicy.load()
    assert retry_delay(p, 1, rng=lambda: 0) == 0
    assert retry_delay(p, 2, rng=lambda: 0.5) == p.initial_backoff
    assert retry_delay(p, 10, rng=lambda: 1) == p.max_backoff
    assert retry_delay(p, 2, 3, lambda: 0.1) == 3


async def test_retry_accounting(setup):
    g, clock, (_, medium, _) = setup(medium=[failure(usage=KNOWN)], limits={"request_capacity": 1})
    r = await g.complete(request(model="mock-medium"))
    assert r.attempts == medium.calls == 2 and not r.fallback_used
    assert clock.waits == [0.025]
    assert r.accounting_complete and r.known_cost_usd == Decimal("0.000016")
    records = g.governance.reservations()
    assert len({a.reservation_id for a in records}) == 2
    assert all(a.request_id == r.request_id for a in records)
    assert g.governance.metrics.admitted == 1
    g.governance.reconcile(records[0].reservation_id, KNOWN)
    assert g.governance.metrics.actual_cost == r.known_cost_usd
    with pytest.raises(ProviderError, match="REQUEST_RATE_LIMITED"):
        await g.complete(request())


async def test_retry_after_and_health(setup):
    g, clock, _ = setup(medium=[failure(Code.RATE_LIMITED, retry_after=2)], failure_threshold=1)
    r = await g.complete(request(model="mock-medium"))
    assert r.attempts == 2 and clock.waits == [2]
    assert not r.accounting_complete and g.governance.metrics.unresolved == 1
    assert g.executor.circuit(g.models.resolve("mock-medium")).state == State.CLOSED


async def test_fallback_and_cache(setup):
    g, _, (local, medium, _) = setup(local=[failure(), failure()])
    req = request("What is ML?", task="general")
    r = await g.complete(req)
    assert r.attempts == 3 and r.fallback_used and r.model == "mock-medium"
    assert r.provider == "mock-openai" and not r.accounting_complete
    assert g.executor.metrics.recent[-1].attempts[-1].fallback_reason == Code.PROVIDER_UNAVAILABLE
    hit = await g.complete(req.model_copy(update={"model": "mock-medium"}))
    assert hit.cache_status == "EXACT_HIT" and hit.attempts == hit.known_cost_usd == 0
    assert hit.accounting_complete and not hit.fallback_used
    primary = await g.complete(req)
    assert primary.cache_status == "MISS" and primary.model == "mock-small"
    assert (local.calls, medium.calls) == (3, 1)


@pytest.mark.parametrize("code", [Code.AUTHENTICATION_ERROR, Code.INVALID_REQUEST,
                                  Code.MODEL_NOT_FOUND, Code.TIMEOUT, Code.BUDGET_EXCEEDED])
async def test_terminal(setup, code):
    g, clock, adapters = setup(local=[failure(code)])
    with pytest.raises(ProviderError, match=code.value):
        await g.complete(request())
    assert sum(p.calls for p in adapters) == 1 and not clock.waits


async def test_explicit_default_and_opt_in(setup):
    for enabled in (False, True):
        g, _, adapters = setup(local=[failure(), failure()], explicit_fallback=enabled)
        if enabled:
            assert (await g.complete(request(model="mock-small"))).model == "mock-medium"
        else:
            with pytest.raises(ProviderError, match="PROVIDER_UNAVAILABLE"):
                await g.complete(request(model="mock-small"))
            assert adapters[1].calls == 0


async def test_circuit_and_recovery(setup):
    g, clock, (local, medium, _) = setup(local=[failure(), failure(), failure()],
                                         failure_threshold=2, cooldown=10)
    breaker = g.executor.circuit(g.models.resolve("mock-small"))
    assert (await g.complete(request())).model == "mock-medium"
    assert breaker.state == State.OPEN
    assert (await g.complete(request())).attempts == 1
    assert local.calls == 2 and medium.calls == 2
    clock.now += 10
    assert (await g.complete(request())).fallback_used
    assert breaker.state == State.OPEN
    clock.now += 10
    assert (await g.complete(request())).model == "mock-small"
    assert [state for _, state in breaker.transitions] == [
        "CLOSED", "OPEN", "HALF_OPEN", "OPEN", "HALF_OPEN", "CLOSED"
    ]


def test_concurrent_probes():
    clock = Clock()
    breaker = CircuitBreaker(ResiliencePolicy.load().model_copy(update={"failure_threshold": 1}), clock)
    old = breaker.acquire()
    breaker.finish(breaker.acquire(), False)
    breaker.finish(old, True)
    assert breaker.state == State.OPEN
    clock.now = 30
    with ThreadPoolExecutor(max_workers=8) as pool:
        probes = [t for t in pool.map(lambda _: breaker.acquire(), range(32)) if t]
    assert len(probes) == 1
    breaker.finish(probes[0], None)
    breaker.finish(breaker.acquire(), True)
    assert breaker.state == State.CLOSED


async def test_quality_and_all_down(setup):
    g, _, adapters = setup(large=[failure(), failure()])
    with pytest.raises(ProviderError, match="PROVIDER_UNAVAILABLE"):
        await g.complete(request("Prove this theorem"))
    assert [p.calls for p in adapters] == [0, 0, 2]
    g, _, adapters = setup([failure()], [failure()], [failure()], max_attempts_per_provider=1)
    with pytest.raises(ProviderError, match="PROVIDER_UNAVAILABLE"):
        await g.complete(request())
    assert [p.calls for p in adapters] == [1, 1, 1]


async def test_overall_limit(setup):
    g, _, adapters = setup([failure(), failure()], [failure()], max_attempts=3)
    with pytest.raises(ProviderError, match="PROVIDER_UNAVAILABLE"):
        await g.complete(request())
    assert [p.calls for p in adapters] == [2, 1, 0]


async def test_budget_rejects_fallback(setup):
    g, _, adapters = setup([failure()], max_attempts_per_provider=1,
                           limits={"daily_budget_usd": Decimal("0.0001")})
    with pytest.raises(ProviderError, match="BUDGET_EXCEEDED"):
        await g.complete(request())
    assert [p.calls for p in adapters] == [1, 0, 0]
    assert len(g.governance.reservations()) == 1
    assert g.governance.metrics.unresolved == 1


async def test_deadline(setup):
    g, clock, adapters = setup([failure()], request_deadline=0.1)

    async def delayed(delay):
        clock.now += 1
    g.executor.sleep = delayed
    with pytest.raises(ProviderError, match="TIMEOUT"):
        await g.complete(request())
    assert sum(p.calls for p in adapters) == 1


@pytest.mark.parametrize("cancel", [True, False])
async def test_timeout_and_cancellation(setup, cancel):
    g, _, adapters = setup(attempt_timeout=1 if cancel else 0.01)
    started = asyncio.Event()

    async def hang(req):
        started.set()
        await asyncio.Event().wait()
    adapters[0].complete = hang
    task = asyncio.create_task(g.complete(request()))
    await started.wait()
    if cancel:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        with pytest.raises(ProviderError, match="TIMEOUT"):
            await task
    assert g.governance.metrics.unresolved == 1
    assert g.governance.reservations()[0].actual_cost is None
    assert adapters[1].calls == 0


async def test_no_replay_for_tools(setup):
    g, _, adapters = setup(medium=[failure()])
    with pytest.raises(ProviderError):
        await g.complete(request(required_capabilities=["tool_calling"]))
    assert [p.calls for p in adapters] == [0, 1, 0]


async def test_http_trace(setup, monkeypatch):
    import httpx
    from app import main

    g, _, _ = setup(local=[failure(usage=KNOWN), failure()])
    monkeypatch.setitem(main.gateways, "engineering", g)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test",
                                 headers={"X-API-Key": os.environ["GATEWAY_ENGINEERING_KEY"]}) as client:
        response = await client.post("/api/v1/chat/completions", json=request().model_dump(mode="json"))
    assert response.status_code == 200
    data = response.json()
    assert data["model"] == "mock-medium" and data["attempts"] == 3
    assert data["fallback_used"] and not data["accounting_complete"]
    assert Decimal(data["known_cost_usd"]) == Decimal("0.0000115")
    assert "reservation" not in data and "failure" not in data
    trace = g.executor.metrics.recent[-1]
    assert trace.request_id == data["request_id"] and trace.original_model == "mock-small"
    assert trace.unresolved_cost == Decimal("0.0000386")


async def test_retry_after_larger_than_deadline(setup):
    g, clock, adapters = setup(local=[failure(Code.RATE_LIMITED, retry_after=60)])
    result = await g.complete(request())
    assert result.fallback_used and result.attempts == 2
    assert adapters[0].calls == 1 and not clock.waits


async def test_disabled_during_backoff(setup):
    g, _, adapters = setup(local=[failure(), failure()])

    async def disable(delay):
        g.models.resolve("mock-medium").enabled = False

    g.executor.sleep = disable
    result = await g.complete(request())
    assert result.model == "mock-large" and adapters[1].calls == 0


async def test_circuit_neutral_rejection(setup):
    g, clock, adapters = setup(local=[failure()], failure_threshold=1, limits={"token_capacity": 130})
    with pytest.raises(ProviderError, match="PROVIDER_UNAVAILABLE"):
        await g.complete(request(model="mock-small"))
    breaker = g.executor.circuit(g.models.resolve("mock-small"))
    clock.now = 30
    with pytest.raises(ProviderError, match="REQUEST_EXCEEDS_TOKEN_CAPACITY"):
        await g.complete(request(model="mock-small", max_output_tokens=129))
    assert breaker.state == State.HALF_OPEN and adapters[0].calls == 1
    await g.complete(request(model="mock-small"))
    assert breaker.state == State.CLOSED
