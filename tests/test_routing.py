import os
from decimal import Decimal
from unittest.mock import Mock

import httpx
import pytest
from pydantic import ValidationError

from app.main import app, gateways
from app.models.chat import GatewayRequest
from app.models.registry import ModelRegistry
from app.routing.cost_estimator import estimate_cost
from app.routing.model_router import ModelRouter, RoutingFailure
from app.routing.routing_policy import RoutingPolicy
from app.routing.task_classifier import classify

gateway = gateways["engineering"]


def request(prompt="Hello world", model="auto", **options):
    return GatewayRequest(model=model, messages=[{"role": "user", "content": prompt}], **options)


@pytest.fixture
def models():
    return ModelRegistry()


@pytest.fixture
def router():
    return ModelRouter(RoutingPolicy.load())


@pytest.mark.parametrize("prompt,task", [
    ("Classify sentiment", "classification"),
    ("Summarize this", "summarization"),
    ("What is HTTP?", "question_answering"),
    ("Write a Python function", "code_generation"),
    ("Prove the theorem", "complex_reasoning"),
    ("Classify and summarize", "complex_reasoning"),
    ("Hello", "general"),
])
def test_classifier(prompt, task):
    assert classify(request(prompt)) == task
    assert classify(request(prompt, task="general")) == "general"


@pytest.mark.parametrize("key,value", [
    ("min_quality", 1.1), ("max_cost_usd", "-1"), ("max_p95_ms", 0), ("typo", 1),
])
def test_policy_validation(key, value):
    data = RoutingPolicy.load().model_dump()
    data["tasks"]["general"][key] = value
    with pytest.raises(ValidationError):
        RoutingPolicy.model_validate(data)


def test_incomplete_policy():
    data = RoutingPolicy.load().model_dump()
    del data["tasks"]["general"]
    with pytest.raises(ValidationError):
        RoutingPolicy.model_validate(data)


def test_decimal_cost_and_ranking(router, models):
    req = request()
    limits = router.policy.requirements(req)
    assert estimate_cost(models.resolve("mock-small"), limits) == Decimal("0.0000386")
    decision = router.route(req, models)
    assert decision.eligible == ["mock-small", "mock-medium", "mock-large"]
    assert decision.estimated_cost_usd == Decimal("0.0000386")
    assert decision.policy_version == "fictional-v1"


def test_ties(router, models):
    small, medium, large = models.all_models()
    for model in (small, medium, large):
        model.input_usd_per_million_tokens = 1
        model.output_usd_per_million_tokens = 1
    assert router.route(request(), models).selected_model == large.model
    for model in (small, medium, large):
        model.quality_scores["general"] = 1
    assert router.route(request(), models).selected_model == small.model
    for model in (small, medium, large):
        model.estimated_p95_ms = 100
    assert router.route(request(), models).selected_model == large.model


def test_missing_and_disabled(router, models):
    small, medium, large = models.all_models()
    small.enabled = False
    del medium.quality_scores["general"]
    large.estimated_p95_ms = None
    with pytest.raises(RoutingFailure) as failure:
        router.route(request(), models)
    assert failure.value.rejected == {
        small.model: ["disabled"], medium.model: ["missing quality"], large.model: ["missing latency"]
    }


def test_constraints(router, models):
    decision = router.route(request(required_capabilities=["tool_calling"]), models)
    assert decision.rejected == {"mock-small": ["missing capability: tool_calling"]}
    assert decision.selected_model == "mock-medium"
    decision = router.route(request("word " * 8065), models)
    assert decision.selected_model == "mock-large"
    assert decision.rejected == {m: ["context window"] for m in ("mock-small", "mock-medium")}
    assert router.route(request("word " * 1920), models).selected_model == "mock-small"
    assert router.route(request(max_output_tokens=257), models).selected_model == "mock-medium"


def test_limits_only_tighten(router, models):
    decision = router.route(request("Classify this", max_p95_ms=5000, max_cost_usd=1), models)
    assert decision.rejected == {"mock-large": ["latency", "cost"]}
    assert router.route(request(max_cost_usd="0.0000386"), models).eligible == ["mock-small"]
    models.resolve("mock-small").estimated_p95_ms = 400
    assert router.route(request(max_p95_ms=300), models).selected_model == "mock-medium"


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def client():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test",
                                 headers={"X-API-Key": os.environ["GATEWAY_ENGINEERING_KEY"]}) as c:
        yield c


@pytest.mark.anyio
@pytest.mark.parametrize("prompt,expected", [
    ("Classify this", "mock-small"),
    ("Write a Python function", "mock-medium"),
    ("Prove this theorem", "mock-large"),
])
async def test_auto_api(client, prompt, expected):
    response = await client.post("/api/v1/chat/completions", json=request(prompt).model_dump(mode="json"))
    assert response.status_code == 200
    assert response.json()["model"] == expected
    assert "rejected" not in response.json()


@pytest.mark.anyio
@pytest.mark.parametrize("options", [
    {"model": "mock-small", "task": "code_generation", "min_quality": 0},
    {"model": "mock-large", "task": "classification", "max_p95_ms": 5000},
    {"model": "mock-medium", "max_cost_usd": 0},
    {"max_p95_ms": 50}, {"max_cost_usd": "0.000001"}, {"min_quality": 1},
    {"required_capabilities": ["vision"]},
])
async def test_no_execution(client, monkeypatch, options):
    lookup = Mock(side_effect=AssertionError("Provider lookup before successful routing"))
    monkeypatch.setattr(gateway.providers, "get", lookup)
    body = request(**options).model_dump(mode="json")
    response = await client.post("/api/v1/chat/completions", json=body)
    assert response.status_code == 422
    assert response.json() == {"error": {"code": "NO_ELIGIBLE_MODEL"}}
    lookup.assert_not_called()
