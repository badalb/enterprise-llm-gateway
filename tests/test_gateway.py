import os
import json
import socket

import httpx
import pytest

from app.main import app, gateways
from app.models.registry import CATALOG, ModelRegistry
from app.providers.base import ErrorCode, ProviderError, ProviderRegistry
from app.providers.mock import MockLocalProvider

gateway = gateways["engineering"]

CHAT = "/api/v1/chat/completions"
BODY = {"model": "mock-small", "messages": [{"role": "user", "content": "Hello world"}]}
pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def client(monkeypatch):
    def offline(*args, **kwargs):
        pytest.fail("Unexpected network access")

    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setattr(socket, "getaddrinfo", offline)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test",
                                 headers={"X-API-Key": os.environ["GATEWAY_ENGINEERING_KEY"]}) as c:
        yield c


def test_providers():
    registry = ProviderRegistry()
    adapter = MockLocalProvider()
    registry.register(adapter)
    assert registry.get("mock-local") is adapter
    with pytest.raises(ValueError):
        registry.register(adapter)
    with pytest.raises(ProviderError, match="PROVIDER_UNAVAILABLE"):
        registry.get("missing")


async def test_catalog(client, tmp_path, monkeypatch):
    entries = json.loads(CATALOG.read_text())
    assert (await client.get("/api/v1/models")).json() == entries
    entries[0]["enabled"] = False
    path = tmp_path / "models.json"
    path.write_text(json.dumps(entries))
    monkeypatch.setattr(gateway, "models", ModelRegistry(path))
    assert (await client.get("/api/v1/models")).json() == entries[1:]
    response = await client.post(CHAT, json=BODY)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "MODEL_NOT_FOUND"
    path.write_text(json.dumps(entries * 2))
    with pytest.raises(ValueError):
        ModelRegistry(path)


@pytest.mark.parametrize("size,label", [("small", "Local"), ("medium", "OpenAI"), ("large", "Anthropic")])
async def test_completion(client, size, label):
    body = dict(BODY, model=f"mock-{size}")
    if size != "small":
        body["temperature"] = 0.5
    response = await client.post(CHAT, json=body)
    assert response.status_code == 200
    data = response.json()
    assert data.pop("attempts") == 1
    assert data.pop("fallback_used") is False
    assert data.pop("accounting_complete") == (size != "small")
    assert float(data.pop("known_cost_usd")) >= 0
    assert data.pop("latency_ms") >= 0
    assert data.pop("request_id")
    assert data.pop("cache_status") == "BYPASS"
    assert data.pop("cache_lookup_ms") == 0
    assert data.pop("request_latency_ms") >= 0
    usage = ({"source": "unknown", "input_tokens": None, "output_tokens": None}
             if size == "small" else {"source": "simulated", "input_tokens": 2, "output_tokens": 3})
    assert data == dict(model=body["model"], provider=f"mock-{label.lower()}",
                        text=f"{label}: Hello world", finish_reason="stop", usage=usage)
    short = (await client.post(CHAT, json=dict(body, max_output_tokens=1))).json()
    assert short["finish_reason"] == "length"
    assert short["text"] == label + ":"


@pytest.mark.parametrize("changes", [
    {"model": "auto", "task": "invalid"}, {"messages": []}, {"temperature": 0}, {"temperature": 3, "model": "mock-large"},
    {"max_output_tokens": 257}, {"max_output_tokens": 0}, {"stream": True},
    {"messages": [{"role": "user", "content": "x " * 2048}]},
    {"messages": [{"role": "bad", "content": "private"}]},
])
async def test_invalid(client, changes):
    response = await client.post(CHAT, json=BODY | changes)
    assert response.status_code == 400
    assert response.json() == {"error": {"code": "INVALID_REQUEST"}}


async def test_unknown(client):
    response = await client.post(CHAT, json=dict(BODY, model="missing"))
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "MODEL_NOT_FOUND"


@pytest.mark.parametrize("error,status,code", [
    (TimeoutError("private"), 504, "TIMEOUT"),
    (RuntimeError("private"), 503, "PROVIDER_UNAVAILABLE"),
    (ProviderError(ErrorCode.RATE_LIMITED), 429, "RATE_LIMITED"),
    (ProviderError(ErrorCode.AUTHENTICATION_ERROR), 502, "AUTHENTICATION_ERROR"),
    (ProviderError(ErrorCode.INVALID_REQUEST), 400, "INVALID_REQUEST"),
    (ProviderError(ErrorCode.MODEL_NOT_FOUND), 404, "MODEL_NOT_FOUND"),
])
async def test_failure(client, monkeypatch, error, status, code):
    async def fail(request):
        raise error

    monkeypatch.setattr(gateway.providers.get("mock-local"), "complete", fail)
    response = await client.post(CHAT, json=BODY)
    assert response.status_code == status
    assert response.json() == {"error": {"code": code}}
