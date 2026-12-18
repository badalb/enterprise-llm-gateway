import asyncio
import logging
import os
from collections import deque
from decimal import Decimal
from secrets import token_urlsafe
from unittest.mock import AsyncMock

import httpx
import pytest

from app import main
from app.core.config import Settings
from app.execution.concurrency_manager import ConcurrencyManager
from app.governance.governance_service import GovernanceService
from app.providers.base import ErrorCode, ProviderError
from app.security.tenant_registry import TenantRegistry

pytestmark = pytest.mark.anyio
CHAT = "/api/v1/chat/completions"
JOBS = "/api/v1/jobs"
MODELS = "/api/v1/models"
BODY = {"model": "mock-medium", "messages": [{"role": "user", "content": "Hello world"}],
        "max_output_tokens": 8}


def headers(name="engineering"):
    var = name.replace("-", "_").upper()
    return {"X-API-Key": os.environ[f"GATEWAY_{var}_KEY"]}


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def client(monkeypatch):
    for name in main.policy.tenants:
        monkeypatch.setitem(main.gateways, name, main.build_gateway(name))
    monkeypatch.setattr(main.policy, "workers", 1)
    monkeypatch.setattr(main.policy, "queue_capacity", 1)
    async with main.app.router.lifespan_context(main.app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                     base_url="http://test") as c:
            yield c
    assert not main.app.state.jobs.workers and not main.app.state.jobs.running


async def wait_for_state(client, key, state, tenant="engineering"):
    async with asyncio.timeout(2):
        while True:
            r = await client.get(f"{JOBS}/{key}", headers=headers(tenant))
            assert r.status_code == 200
            if r.json()["state"] == state:
                return r.json()
            await asyncio.sleep(0)


@pytest.fixture
def blocked(monkeypatch):
    entered, release = asyncio.Event(), asyncio.Event()
    adapter = main.providers.get("mock-openai")
    original = adapter.complete

    async def hold(request):
        entered.set()
        await release.wait()
        return await original(request)

    monkeypatch.setattr(adapter, "complete", hold)
    return entered, release


async def test_auth(client, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="gateway.audit")
    assert (await client.get("/health")).json() == {"status": "ok"}
    assert (await client.get(MODELS)).status_code == 401
    assert (await client.get(MODELS, headers={"X-API-Key": token_urlsafe()})).status_code == 401
    assert (await client.get(MODELS, headers=headers())).status_code == 200
    for method, path in [("POST", CHAT), ("POST", JOBS), ("GET", JOBS + "/id"), ("DELETE", JOBS + "/id")]:
        assert (await client.request(method, path, json=BODY)).status_code == 401
    assert (await client.post(CHAT, headers=headers(), json=BODY)).status_code == 200
    assert headers()["X-API-Key"] not in caplog.text and "Hello world" not in caplog.text
    assert any(getattr(r, "tenant", "") == "engineering" for r in caplog.records)
    monkeypatch.setattr(main.policy.tenants["engineering"], "enabled", False)
    assert (await client.get(MODELS, headers=headers())).status_code == 401


def test_closed_config():
    policy = main.policy.model_copy(deep=True)
    key = token_urlsafe()
    with pytest.raises(ValueError, match="duplicate"):
        TenantRegistry(policy, Settings(analytics_key=key, engineering_key=key), main.catalog)
    empty = TenantRegistry(policy, Settings(engineering_key=None), main.catalog)
    with pytest.raises(ProviderError):
        empty.authenticate(headers()["X-API-Key"])
    del policy.tenants["analytics"]
    with pytest.raises(ValueError):
        TenantRegistry(policy, Settings(), main.catalog)


async def test_authorization_and_limits(client):
    support = headers("customer-support") | {"X-Tenant-ID": "engineering"}
    models = (await client.get(MODELS, headers=support)).json()
    assert [m["model"] for m in models] == ["mock-small", "mock-medium"]
    for path in [JOBS, CHAT]:
        assert (await client.post(path, headers=support, json=dict(BODY, model="mock-large"))).status_code == 403
        assert (await client.post(path, headers=support, json=dict(BODY, tenant="engineering"))).status_code == 400
    r = await client.post(CHAT, headers=support, json=dict(BODY, model="auto", task="complex_reasoning"))
    assert r.status_code == 422
    r = await client.post(CHAT, headers=headers("analytics"), json=dict(BODY, model="auto"))
    assert r.json()["model"] == "mock-medium"
    r = await client.post(CHAT, headers=support, json=dict(BODY, messages=BODY["messages"] * 65))
    assert r.status_code == 400
    assert (await client.post(CHAT, headers=support, content=b"x" * 131073)).status_code == 413


async def test_unauthorized_fallback(client, monkeypatch):
    medium = AsyncMock(side_effect=ProviderError(ErrorCode.PROVIDER_UNAVAILABLE))
    local = AsyncMock()
    monkeypatch.setattr(main.providers.get("mock-openai"), "complete", medium)
    monkeypatch.setattr(main.providers.get("mock-local"), "complete", local)
    r = await client.post(CHAT, headers=headers("analytics"), json=dict(BODY, model="auto"))
    assert r.json()["model"] == "mock-large" and r.json()["fallback_used"]
    local.assert_not_awaited()
    r = await client.post(CHAT, headers=headers("customer-support"),
                          json=dict(BODY, model="auto", min_quality=0.85))
    assert r.status_code == 503


@pytest.mark.parametrize("limit,code", [
    ({"request_capacity": 1}, "REQUEST_RATE_LIMITED"),
    ({"token_capacity": 10}, "TOKEN_RATE_LIMITED"),
    ({"daily_tokens": 10}, "TOKEN_QUOTA_EXCEEDED"),
    ({"daily_budget_usd": Decimal("0.000030")}, "BUDGET_EXCEEDED"),
])
async def test_isolated_resources(client, limit, code):
    for name, service in main.gateways.items():
        policy = main.policy.tenants[name].governance.model_copy(update=limit)
        service.governance = GovernanceService(policy, lambda: 0, scope=name)
    assert (await client.post(CHAT, headers=headers(), json=BODY)).status_code == 200
    r = await client.post(CHAT, headers=headers(), json=BODY)
    assert r.json()["error"]["code"] == code
    assert (await client.post(CHAT, headers=headers("analytics"), json=BODY)).status_code == 200
    for name in ("engineering", "analytics"):
        records = main.gateways[name].governance.reservations()
        assert len(records) == 1 and records[0].scope == name


async def test_isolated_cache(client):
    for tenant, text, expected in [
        ("engineering", "What is ML?", "MISS"),
        ("customer-support", "Can you explain machine learning?", "MISS"),
        ("engineering", "What is ML?", "EXACT_HIT"),
        ("customer-support", "What is ML?", "SEMANTIC_HIT"),
        ("analytics", "What is ML?", "MISS"),
        ("analytics", "Can you explain machine learning?", "MISS"),
    ]:
        r = await client.post(CHAT, headers=headers(tenant),
                              json=dict(BODY, messages=[dict(role="user", content=text)]))
        assert r.json()["cache_status"] == expected


@pytest.mark.parametrize("global_cap,tenant_cap,provider_cap,other", [
    (1, 2, 2, "analytics"), (2, 1, 2, "engineering"), (2, 2, 1, "analytics"),
])
async def test_concurrency(client, blocked, global_cap, tenant_cap, provider_cap, other):
    limits = ConcurrencyManager(global_cap, {name: tenant_cap for name in main.gateways}, provider_cap, 0.01)
    for service in main.gateways.values():
        service.concurrency = limits
    entered, release = blocked
    first = asyncio.create_task(client.post(CHAT, headers=headers(), json=BODY))
    await asyncio.wait_for(entered.wait(), 1)
    second = await client.post(CHAT, headers=headers(other), json=BODY)
    assert second.status_code == 503 and second.json()["error"]["code"] == "OVERLOADED"
    release.set()
    assert (await first).status_code == 200
    assert (await client.post(CHAT, headers=headers(other), json=BODY)).status_code == 200


async def test_job_accounting_expiry(client):
    jobs = main.app.state.jobs
    jobs.clock = lambda: 0
    service = main.gateways["engineering"]
    policy = main.policy.tenants["engineering"].governance.model_copy(update={"request_capacity": 1})
    service.governance = GovernanceService(policy, lambda: 0, scope="engineering")
    r = await client.post(JOBS, headers=headers(), json=BODY)
    assert r.status_code == 202 and r.json()["state"] == "QUEUED"
    key = r.json()["job_id"]
    result = await wait_for_state(client, key, "SUCCEEDED")
    assert result["result"]["text"] == "OpenAI: Hello world"
    assert len(service.governance.reservations()) == 1
    assert (await client.post(CHAT, headers=headers(), json=BODY)).status_code == 429
    jobs.clock = lambda: main.policy.result_ttl
    assert (await client.get(f"{JOBS}/{key}", headers=headers())).status_code == 404


async def test_pressure_and_cancellation(client, blocked):
    entered, release = blocked
    jobs = main.app.state.jobs
    first = (await client.post(JOBS, headers=headers(), json=BODY)).json()["job_id"]
    await asyncio.wait_for(entered.wait(), 1)
    second = (await client.post(JOBS, headers=headers(), json=BODY)).json()["job_id"]
    assert jobs.get(main.registry.contexts["engineering"], second).state == "QUEUED"
    full = await client.post(JOBS, headers=headers(), json=BODY)
    assert full.status_code == 503 and full.json()["error"]["code"] == "QUEUE_FULL"
    for key in [first, second]:
        for method in [client.get, client.delete]:
            assert (await method(f"{JOBS}/{key}", headers=headers("analytics"))).status_code == 404
    await client.delete(f"{JOBS}/{second}", headers=headers())
    await wait_for_state(client, second, "CANCELLED")
    await client.delete(f"{JOBS}/{first}", headers=headers())
    await wait_for_state(client, first, "CANCELLED")
    service = main.gateways["engineering"]
    assert len(service.governance.reservations()) == service.governance.metrics.unresolved == 1
    release.set()
    third = (await client.post(JOBS, headers=headers(), json=BODY)).json()["job_id"]
    await wait_for_state(client, third, "SUCCEEDED")


async def test_policy_revocation(client, blocked, monkeypatch):
    entered, release = blocked
    await client.post(JOBS, headers=headers(), json=BODY)
    await asyncio.wait_for(entered.wait(), 1)
    key = (await client.post(JOBS, headers=headers("analytics"), json=BODY)).json()["job_id"]
    monkeypatch.setattr(main.policy.tenants["analytics"], "version", "revoked")
    release.set()
    async with asyncio.timeout(1):
        while main.app.state.jobs.jobs[key].view.state != "FAILED":
            await asyncio.sleep(0)
    assert main.app.state.jobs.jobs[key].view.error == "FORBIDDEN"
    assert not main.gateways["analytics"].governance.reservations()


async def test_failure_release_and_retention(client, monkeypatch):
    monkeypatch.setattr(main.policy, "retained_results", 1)
    service = main.gateways["engineering"]
    service.concurrency = ConcurrencyManager(1, {"engineering": 1}, 1, 0.02)
    adapter = main.providers.get("mock-openai")
    monkeypatch.setattr(adapter, "script", deque([TimeoutError()]))
    first = (await client.post(JOBS, headers=headers(), json=BODY)).json()["job_id"]
    assert (await wait_for_state(client, first, "FAILED"))["error"] == "TIMEOUT"
    second = (await client.post(JOBS, headers=headers(), json=BODY)).json()["job_id"]
    await wait_for_state(client, second, "SUCCEEDED")
    assert (await client.get(f"{JOBS}/{first}", headers=headers())).status_code == 404


async def test_shutdown(client, blocked):
    entered, _ = blocked
    key = (await client.post(JOBS, headers=headers(), json=BODY)).json()["job_id"]
    await asyncio.wait_for(entered.wait(), 1)
    jobs = main.app.state.jobs
    await asyncio.wait_for(jobs.stop(), 1)
    assert jobs.jobs[key].view.state == "CANCELLED"
    assert not jobs.workers and not jobs.running


async def test_provider_slot_free_during_backoff(client, monkeypatch):
    limits = ConcurrencyManager(2, {name: 1 for name in main.gateways}, 1, 0.02)
    for service in main.gateways.values():
        service.concurrency = limits
    sleeping, resume = asyncio.Event(), asyncio.Event()

    async def pause(delay):
        sleeping.set()
        await resume.wait()

    adapter = main.providers.get("mock-openai")
    monkeypatch.setattr(adapter, "script", deque([ProviderError(ErrorCode.PROVIDER_UNAVAILABLE)]))
    main.gateways["engineering"].executor.sleep = pause
    key = (await client.post(JOBS, headers=headers(), json=BODY)).json()["job_id"]
    await asyncio.wait_for(sleeping.wait(), 1)
    assert (await client.post(CHAT, headers=headers("analytics"), json=BODY)).status_code == 200
    assert (await client.post(CHAT, headers=headers(), json=BODY)).status_code == 503
    resume.set()
    job = await wait_for_state(client, key, "SUCCEEDED")
    assert job["result"]["attempts"] == 2


async def test_deadline_and_partial_acquisition_cleanup():
    limits = ConcurrencyManager(1, {"a": 1, "b": 1}, 1, 1)
    async with limits.request("a", 1):
        with pytest.raises(ProviderError, match="TIMEOUT"):
            async with limits.request("b", 0.01):
                pytest.fail("Global capacity exceeded")
    async with limits.request("b", 1):
        assert limits.tenants["b"].locked()


async def test_exact_isolation_and_versioned_scope(client):
    body = dict(BODY, messages=[dict(role="user", content="What is ML?")])
    for name in ["engineering", "customer-support"]:
        response = await client.post(CHAT, headers=headers(name), json=body)
        assert response.json()["cache_status"] == "MISS"
        assert main.gateways[name].governance.reservations()[0].scope == name
    assert not main.gateways["analytics"].governance.reservations()


async def test_chunked_limit(client):
    async def chunks():
        for _ in range(3):
            yield b"x" * 65536

    response = await client.post(CHAT, content=chunks(), headers=headers())
    assert response.status_code == 413
    assert not main.gateways["engineering"].governance.reservations()
