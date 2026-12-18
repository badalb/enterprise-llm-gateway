import os
import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from decimal import Decimal
from unittest.mock import AsyncMock

import httpx
import pytest

from app.caching.cache_key import cache_key
from app.caching.cache_manager import CacheManager
from app.caching.cache_models import CacheScope, Entry, Query
from app.caching.cache_policy import CachePolicy
from app.caching.semantic_cache import cosine_similarity, nearest
from app.gateway.service import GatewayService
from app.main import app, gateways
from app.models.chat import Completion, GatewayRequest, Usage

gateway = gateways["engineering"]

pytestmark = pytest.mark.anyio
SCOPE = CacheScope()
QUESTION = "What is machine learning?"
PARAPHRASE = "Can you explain ML?"


def ask(text=QUESTION, **options):
    return GatewayRequest.model_validate({
        "model": "mock-medium", "task": "question_answering",
        "messages": [{"role": "user", "content": text}], **options,
    })


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture(autouse=True)
def cache(monkeypatch):
    manager = CacheManager(CachePolicy.load())
    monkeypatch.setattr(gateway, "cache", manager)
    return manager


@pytest.fixture
def provider(monkeypatch):
    adapter = gateway.providers.get("mock-openai")
    spy = AsyncMock(wraps=adapter.complete)
    monkeypatch.setattr(adapter, "complete", spy)
    return spy


async def test_api(cache, provider):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test",
                                 headers={"X-API-Key": os.environ["GATEWAY_ENGINEERING_KEY"]}) as c:
        async def post(text, **fields):
            return await c.post("/api/v1/chat/completions", json={
                "model": "auto", "messages": [{"role": "user", "content": text}], **fields,
            })
        results = [(await post(text)).json() for text in (QUESTION, QUESTION, PARAPHRASE)]
        assert [r["cache_status"] for r in results] == ["MISS", "EXACT_HIT", "SEMANTIC_HIT"]
        assert len({r["request_id"] for r in results}) == 3
        assert len({r["text"] for r in results}) == 1
        for r in results[1:]:
            assert r["usage"] == dict(source="cache", input_tokens=0, output_tokens=0)
            assert r["request_latency_ms"] >= r["cache_lookup_ms"] > 0
            assert r["latency_ms"] == 0
        provider.assert_awaited_once()
        assert (await post(QUESTION, tenant="other")).status_code == 400
        assert (await post(QUESTION, cache_bypass=True)).json()["cache_status"] == "BYPASS"
    m = cache.metrics
    assert (m.total_requests, m.eligible_requests, m.bypasses) == (4, 3, 1)
    assert (m.misses, m.exact_hits, m.semantic_hits) == (1, 1, 1)
    assert m.provider_invocations_avoided == 2 and m.hit_rate == 2 / 3
    assert m.estimated_savings_usd == Decimal("0.000776")
    assert m.mean_lookup_ms > 0


def test_key():
    req = ask()
    assert len(cache_key(req, SCOPE)) == 64
    assert cache_key(req, SCOPE) == cache_key(GatewayRequest(**dict(reversed(list(req.model_dump().items())))), SCOPE)
    messages = [{"role": "system", "content": "Be brief"}, *req.model_dump()["messages"]]
    assert cache_key(ask(messages=messages), SCOPE) != cache_key(req, SCOPE)
    assert cache_key(ask(messages=messages[::-1]), SCOPE) != cache_key(ask(messages=messages), SCOPE)


@pytest.mark.parametrize("field", ["tenant", "authorization", "model_version", "prompt_version",
                                   "context_version", "response_schema"])
async def test_scope(field):
    # Exercise the cache scope contract independently of server-bound credentials.
    source = gateways["engineering"]
    gateway = GatewayService(source.models, source.providers)
    await gateway.complete(ask())
    scope = replace(SCOPE, **{field: "different"})
    for prompt in (PARAPHRASE, QUESTION):
        response = await gateway.complete(ask(prompt), scope=scope)
        assert response.cache_status == ("MISS" if prompt == PARAPHRASE else "SEMANTIC_HIT")
    assert (await gateway.complete(ask(), scope=replace(SCOPE, **{field: ""}))).cache_status == "BYPASS"


@pytest.mark.parametrize("change", [
    {"model": "mock-large"}, {"temperature": 0}, {"max_output_tokens": 100}, {"task": "general"},
])
async def test_configuration(change):
    if "model" in change:
        await gateway.complete(ask(task="general"))
        change = dict(change, task="general")
    else:
        await gateway.complete(ask())
    assert (await gateway.complete(ask(**change))).cache_status == "MISS"


async def test_intent_and_unrelated(cache):
    cache.policy.similarity_threshold = 0.1
    for prompt in (QUESTION, "What are the risks of ML?", "What is gravity?"):
        assert (await gateway.complete(ask(prompt))).cache_status == "MISS"


@pytest.mark.parametrize("req", [
    ask("What is the weather today?"), ask("What is my account balance?"),
    ask(required_capabilities=["tool_calling"]), ask(cache_bypass=True), ask(temperature=0.5),
    ask(messages=ask().model_dump()["messages"] * 2),
])
async def test_bypass(req, cache):
    assert (await gateway.complete(req)).cache_status == "BYPASS"
    assert not cache.store.entries


@pytest.mark.parametrize("flag", ["requires_fresh_data", "side_effects", "sensitive"])
async def test_trusted_bypass(flag):
    await gateway.complete(ask())
    scope = replace(SCOPE, **{flag: True})
    assert (await gateway.complete(ask(), scope=scope)).cache_status == "BYPASS"


async def test_ttl_and_lru(monkeypatch):
    now = 10
    policy = CachePolicy.load().model_copy(update={"capacity": 2, "ttl_seconds": 5})
    manager = CacheManager(policy, clock=lambda: now)
    monkeypatch.setattr(gateway, "cache", manager)
    for prompt in (QUESTION, "What is HTTP?", PARAPHRASE, "What is DNS?"):
        await gateway.complete(ask(prompt))
    assert manager.metrics.evictions == 1
    assert (await gateway.complete(ask("What is HTTP?"))).cache_status == "MISS"
    now += 5
    assert (await gateway.complete(ask("What is DNS?"))).cache_status == "MISS"
    assert manager.metrics.expirations == 2


def test_threshold():
    assert cosine_similarity((0, 0), (0, 0)) == 0
    assert cosine_similarity((1, 0), (0, 1)) == 0
    q = Query("a", "p", "definition", (1, 0))
    entry = Entry(replace(q, vector=(3, 4)), "text", 10)
    assert nearest(q, [entry], 0.6) == entry
    assert nearest(q, [entry], 0.6001) is None
    better = Entry(q, "better", 10)
    assert nearest(q, [better, entry], 0.5) == better


async def test_switches(cache):
    cache.policy.semantic_enabled = False
    await gateway.complete(ask())
    assert (await gateway.complete(ask(PARAPHRASE))).cache_status == "MISS"
    cache.policy.exact_enabled = False
    assert (await gateway.complete(ask())).cache_status == "BYPASS"
    cache.policy.semantic_enabled = True
    await gateway.complete(ask())
    assert (await gateway.complete(ask())).cache_status == "SEMANTIC_HIT"
    cache.policy.allowed_tasks = []
    assert (await gateway.complete(ask())).cache_status == "BYPASS"


async def test_failed_invalid_incomplete(provider):
    from app.providers.base import ProviderError

    provider.side_effect = [
        TimeoutError(), Completion(text="", finish_reason="stop", usage=Usage()),
        Completion(text="partial", finish_reason="length", usage=Usage()),
        Completion(text="done", finish_reason="stop", usage=Usage()),
    ]
    for _ in range(2):
        with pytest.raises(ProviderError):
            await gateway.complete(ask())
    for status in ("MISS", "MISS", "EXACT_HIT"):
        assert (await gateway.complete(ask())).cache_status == status
    assert provider.await_count == 4


async def test_concurrent_hits(cache, provider):
    await gateway.complete(ask())
    results = await asyncio.gather(*(gateway.complete(ask()) for _ in range(20)))
    assert len({r.request_id for r in results}) == 20
    with ThreadPoolExecutor(max_workers=4) as pool:
        context = gateway.context
        scope = replace(SCOPE, tenant=context.tenant, principal=context.principal,
                        policy_version=context.policy_version, authorization=context.scope,
                        provider="mock-openai")
        list(pool.map(lambda _: cache.lookup(ask(), scope, Decimal(0)), range(40)))
    assert cache.metrics.exact_hits == 60
    provider.assert_awaited_once()


async def test_stricter_threshold(cache):
    cache.policy.similarity_threshold = 0.99
    await gateway.complete(ask())
    assert (await gateway.complete(ask(PARAPHRASE))).cache_status == "MISS"


async def test_route_still_required(provider):
    from app.providers.base import ProviderError

    await gateway.complete(ask())
    with pytest.raises(ProviderError, match="NO_ELIGIBLE_MODEL"):
        await gateway.complete(ask(max_cost_usd=0))
    provider.assert_awaited_once()
