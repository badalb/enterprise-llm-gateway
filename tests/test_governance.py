import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock

import httpx
import pytest

from app.governance.governance_models import GovernancePolicy, Status
from app.governance.governance_service import GovernanceService
from app.governance.token_bucket import TokenBucket
from app.main import app, gateways
from app.models.chat import GatewayRequest, Usage
from app.providers.base import ErrorCode, ProviderError

gateway = gateways["engineering"]

START = datetime(2026, 1, 1, 23, 59, 50, tzinfo=UTC)
BODY = {"model": "mock-medium", "max_output_tokens": 8,
        "messages": [{"role": "user", "content": "Hello world"}]}
REQUEST = GatewayRequest(**BODY)
MODEL = gateway.models.resolve(REQUEST.model)
ACTUAL = Usage(source="provider", input_tokens=2, output_tokens=3)
CHAT = "/api/v1/chat/completions"


class Clock:
    seconds = 0

    def service(self, **limits):
        policy = GovernancePolicy.load().model_copy(update=limits)
        return GovernanceService(policy, lambda: self.seconds,
                                 lambda: START + timedelta(seconds=self.seconds))


def reserve(service, key="req"):
    return service.reserve(key, REQUEST, MODEL)


def test_bucket():
    clock = Clock()
    bucket = TokenBucket(10, 2, lambda: clock.seconds)
    assert bucket.acquire(9) == 0
    assert bucket.acquire(6) == 3
    clock.seconds = 2.5
    assert bucket.acquire(6) == 0
    clock.seconds = 100
    assert bucket.acquire(10) == 0
    assert bucket.acquire(1) == 1
    with pytest.raises(ValueError):
        bucket.acquire(11)


def test_quota_budget_warning_and_idempotence():
    service = Clock().service(daily_tokens=10, daily_budget_usd=Decimal("0.000030"))
    first = reserve(service)
    quota, budget = service.balances()
    assert first.status == Status.RESERVED and first.scope == "local-dev"
    assert quota.reserved == 10 and quota.available == 0
    assert budget.reserved == Decimal("0.000026") and budget.warning
    settled = service.reconcile(first.reservation_id, ACTUAL)
    assert settled == service.reconcile(first.reservation_id, ACTUAL)
    assert settled.status == Status.RECONCILED
    quota, budget = service.balances()
    assert quota.reserved == budget.reserved == 0
    assert quota.consumed == quota.available == 5 and quota.utilization == 0.5
    assert budget.consumed == Decimal("0.000011") and not budget.warning
    assert budget.available == Decimal("0.000019")
    with pytest.raises(ValueError):
        service.release(first.reservation_id)
    with pytest.raises(ValueError):
        service.reconcile(first.reservation_id, Usage(source="provider", input_tokens=2, output_tokens=4))


@pytest.mark.parametrize("limits,reason", [
    ({"daily_tokens": 10}, "TOKEN_QUOTA_EXCEEDED"),
    ({"daily_budget_usd": Decimal("0.000026")}, "BUDGET_EXCEEDED"),
])
def test_atomic_rejection_and_no_refund(limits, reason):
    service = Clock().service(token_capacity=20, **limits)
    first = reserve(service)
    before = service.balances()
    with pytest.raises(ProviderError, match=reason):
        reserve(service, "second")
    assert service.balances() == before
    assert service.release(first.reservation_id).status == Status.RELEASED
    second = reserve(service, "third")
    service.release(second.reservation_id)
    with pytest.raises(ProviderError, match="TOKEN_RATE_LIMITED"):
        reserve(service, "fourth")
    assert all(balance.reserved == 0 for balance in service.balances())


def test_concurrent_admission():
    service = Clock().service(daily_tokens=100, daily_budget_usd=Decimal("0.000078"))

    def attempt(i):
        try:
            return reserve(service, str(i)).reservation_id
        except ProviderError as exc:
            assert exc.code == ErrorCode.BUDGET_EXCEEDED
            return None

    with ThreadPoolExecutor(max_workers=12) as pool:
        successes = set(filter(None, pool.map(attempt, range(100))))
    assert len(successes) == service.metrics.admitted == 3
    assert service.metrics.rejected == 97
    quota, budget = service.balances()
    assert quota.reserved == 30 and budget.available == 0


def test_midnight_and_late_usage():
    clock = Clock()
    service = clock.service(daily_tokens=10)
    record = reserve(service)
    for unknown in (None, Usage(), Usage(source="provider", input_tokens=2)):
        assert service.reconcile(record.reservation_id, unknown).status == Status.UNRESOLVED
    assert service.metrics.unresolved == 1
    with pytest.raises(ValueError):
        service.release(record.reservation_id)
    clock.seconds = 10
    assert service.balances()[0].available == 10
    assert service.balances(record.window)[0].reserved == 10
    reserve(service, "today")
    service.reconcile(record.reservation_id, ACTUAL)
    assert service.metrics.unresolved == 0
    assert service.balances(record.window)[0].consumed == 5
    assert service.balances(record.window)[1].consumed == Decimal("0.000011")
    assert service.balances()[0].consumed == service.balances()[1].consumed == 0


@pytest.mark.parametrize("limits,reason", [
    ({"daily_tokens": 10}, "TOKEN_QUOTA_EXCEEDED"),
    ({"daily_budget_usd": Decimal("0.000030")}, "BUDGET_EXCEEDED"),
])
def test_overage(limits, reason):
    service = Clock().service(**limits)
    record = reserve(service)
    usage = Usage(source="simulated", input_tokens=2, output_tokens=12)
    service.reconcile(record.reservation_id, usage)
    assert service.metrics.token_overage == 4
    assert service.metrics.cost_overage == Decimal("0.000012")
    assert service.metrics.actual_cost == Decimal("0.000038")
    with pytest.raises(ProviderError, match=reason):
        reserve(service, "next")


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def client(monkeypatch):
    from app.caching.cache_manager import CacheManager
    from app.caching.cache_policy import CachePolicy

    monkeypatch.setattr(gateway, "cache", CacheManager(CachePolicy.load()))
    monkeypatch.setattr(gateway, "governance", Clock().service())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test",
                                 headers={"X-API-Key": os.environ["GATEWAY_ENGINEERING_KEY"]}) as c:
        yield c


@pytest.mark.anyio
@pytest.mark.parametrize("limits,reason,wait", [
    ({"request_capacity": 1, "requests_per_second": 0.5}, "REQUEST_RATE_LIMITED", "2"),
    ({"token_capacity": 10, "tokens_per_second": 2}, "TOKEN_RATE_LIMITED", "5"),
    ({"token_capacity": 9}, "REQUEST_EXCEEDS_TOKEN_CAPACITY", None),
    ({"daily_tokens": 10}, "TOKEN_QUOTA_EXCEEDED", "10"),
    ({"daily_budget_usd": Decimal("0.000030")}, "BUDGET_EXCEEDED", "10"),
])
async def test_http_rejections(client, monkeypatch, limits, reason, wait):
    clock = Clock()
    service = clock.service(**limits)
    monkeypatch.setattr(gateway, "governance", service)
    adapter = gateway.providers.get(MODEL.provider)
    spy = AsyncMock(wraps=adapter.complete)
    monkeypatch.setattr(adapter, "complete", spy)
    if wait:
        assert (await client.post(CHAT, json=BODY)).status_code == 200
    response = await client.post(CHAT, json=BODY)
    assert response.status_code == (429 if wait else 422)
    assert response.headers.get("retry-after") == wait
    assert response.json() == {"error": {"code": reason}}
    assert service.metrics.rejections[reason] == 1
    assert spy.await_count == int(bool(wait))
    if wait:
        clock.seconds += int(wait)
        assert (await client.post(CHAT, json=BODY)).status_code == 200


@pytest.mark.anyio
async def test_cache_hits(client, monkeypatch):
    service = Clock().service(request_capacity=3, token_capacity=12)
    monkeypatch.setattr(gateway, "governance", service)
    for prompt, status in [("What is machine learning?", "MISS"),
                           ("What is machine learning?", "EXACT_HIT"), ("Can you explain ML?", "SEMANTIC_HIT")]:
        body = dict(BODY, messages=[dict(role="user", content=prompt)])
        assert (await client.post(CHAT, json=body)).json()["cache_status"] == status
    assert (await client.post(CHAT, json=body)).status_code == 429
    assert len(service.reservations()) == 1
    assert service.metrics.cache_hits == 2 and service.metrics.saved_tokens == 24
    assert service.metrics.saved_cost == Decimal("0.000056")


@pytest.mark.anyio
async def test_pre_invocation_failure(client, monkeypatch):
    def missing(_):
        raise ProviderError(ErrorCode.PROVIDER_UNAVAILABLE)

    monkeypatch.setattr(gateway.providers, "get", missing)
    assert (await client.post(CHAT, json=BODY)).status_code == 503
    assert gateway.governance.reservations()[0].status == Status.RELEASED
    assert all(balance.reserved == 0 for balance in gateway.governance.balances())


@pytest.mark.anyio
async def test_timeout_and_unknown(client, monkeypatch):
    adapter = gateway.providers.get(MODEL.provider)
    monkeypatch.setattr(adapter, "complete", AsyncMock(side_effect=TimeoutError()))
    assert (await client.post(CHAT, json=BODY)).status_code == 504
    assert (await client.post(CHAT, json=dict(BODY, model="mock-small"))).status_code == 200
    assert gateway.governance.metrics.unresolved == 2
    assert all(r.actual_cost is None for r in gateway.governance.reservations())
    quota, budget = gateway.governance.balances()
    assert quota.reserved == 20 and budget.reserved == Decimal("0.0000286")


def test_concurrent_duplicate_settlement():
    service = Clock().service()
    record = reserve(service)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: service.reconcile(record.reservation_id, ACTUAL), range(50)))
    assert len(set(results)) == 1
    assert service.metrics.actual_tokens == 5
    assert service.metrics.actual_cost == Decimal("0.000011")


@pytest.mark.anyio
async def test_governance_scope_is_server_controlled(client):
    for key in ("scope", "tenant", "tenant_id"):
        assert (await client.post(CHAT, json={**BODY, key: "other"})).status_code == 400
    assert not gateway.governance.reservations()
