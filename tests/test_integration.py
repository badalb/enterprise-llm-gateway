import json
import logging
from decimal import Decimal

import pytest

from evaluation.evaluator import DATASET, MANDATORY, evaluate, summarize
from evaluation.runtime import runtime
from scripts.demo import demo

pytestmark = pytest.mark.anyio
CHAT = "chat/completions"
BODY = {"model": "auto", "messages": [{"role": "user", "content": "What is ML?"}]}


@pytest.fixture
def anyio_backend():
    return "asyncio"


async def test_authenticated_trace_privacy_and_cache_accounting(caplog):
    caplog.set_level(logging.INFO)
    async with runtime({}) as run:
        assert run.snapshot()["success_rate"] is None
        trace_id = "a" * 32
        headers = {"traceparent": f"00-{trace_id}-123456789abcdef0-01",
                   "X-API-Key": run.keys["engineering"]}
        response = await run.client.post("/api/v1/" + CHAT, headers=headers, json=BODY)
        assert response.headers["x-trace-id"] == trace_id
        assert response.headers["x-request-id"] == response.json()["request_id"]
        initial = run.snapshot()["usage"]
        assert (await run.send("POST", CHAT, None, json=BODY)).status_code == 401
        hit = await run.send("POST", CHAT, json=BODY)
        assert hit.json()["cache_status"] == "EXACT_HIT"
        assert run.snapshot()["usage"] == initial
        assert run.snapshot()["success_rate"] == 2 / 3
        assert run.snapshot()["security_denials"] == 1
        assert run.snapshot()["attempts"] == 1
        spans = run.exporter.get_finished_spans()
        serialized = caplog.text + "".join(s.to_json() for s in spans)
        for sensitive in (headers["X-API-Key"], "What is ML?", response.json()["text"]):
            assert sensitive not in serialized
        assert trace_id in caplog.text
        assert "attempt.id" not in json.dumps(run.snapshot())


async def test_job_parent_and_foreign_denial():
    async with runtime({}) as run:
        submitted = await run.send("POST", "jobs", json=BODY)
        key = submitted.json()["job_id"]
        assert (await run.send("DELETE", f"jobs/{key}", "analytics")).status_code == 404
        job = (await run.wait_job(key, "engineering")).json()
        assert job["state"] == "SUCCEEDED"
        spans = run.exporter.get_finished_spans()
        root = next(s for s in spans if s.name == "gateway.request" and s.attributes.get("job.id") == key)
        worker = next(s for s in spans if s.name == "job.execute")
        assert worker.parent.span_id == root.context.span_id
        assert worker.context.trace_id == root.context.trace_id
        assert worker.attributes["request.id"] == job["result"]["request_id"]
        assert run.snapshot()["requests"] == run.snapshot()["successes"] == 1


async def test_cancellation_retains_hold_and_frees_capacity():
    async with runtime({"block": "mock-openai"}) as run:
        import asyncio
        key = (await run.send("POST", "jobs", json=BODY)).json()["job_id"]
        await asyncio.wait_for(run.entered.wait(), 2)
        active = run.snapshot()
        assert active["concurrency"]["providers"]["mock-openai"] > 0
        assert active["usage"]["outstanding"] == 1
        await run.send("DELETE", f"jobs/{key}")
        assert (await run.wait_job(key, "engineering")).json()["state"] == "CANCELLED"
        final = run.snapshot()
        assert final["usage"]["unresolved"] == 1
        assert Decimal(final["usage"]["unresolved_usd"]) > 0
        assert final["concurrency"]["global"] == final["concurrency"]["providers"]["mock-openai"] == 0
        assert final["success_rate"] == 0 and final["jobs"] == {"CANCELLED": 1}


async def test_retry_and_fallback_trace():
    async with runtime({"scripts": {"mock-local": ["PROVIDER_UNAVAILABLE"] * 2}}) as run:
        response = await run.send("POST", CHAT, json=dict(BODY, task="general"))
        assert response.json()["model"] == "mock-medium"
        metrics = run.snapshot()
        assert metrics["requests"] == 1 and metrics["retries"] == 1
        assert metrics["attempts"] == metrics["usage"]["reservations"] == 3
        assert metrics["usage"]["unresolved"] == 2 and metrics["fallback_rate"] == 1
        spans = run.exporter.get_finished_spans()
        assert {"retry.decision", "retry.backoff", "fallback.decision"} <= {s.name for s in spans}
        ids = lambda name: {s.attributes["attempt.id"] for s in spans if s.name == name}
        assert ids("provider.attempt") == ids("resource.reserve") == ids("usage.reconcile")
        assert len(ids("provider.attempt")) == 3
        assert run.snapshot()["concurrency"]["tenant_peak"] == 0


async def test_gate_fails_closed(tmp_path):
    good = await evaluate()
    assert good["gate"] == "PASS" and set(good["mandatory_coverage"]) == MANDATORY
    rows = good["scenarios"]
    for requirement in MANDATORY:
        subset = [r for r in rows if requirement not in r["covered"]]
        assert summarize(subset)["gate"] == "FAIL"
        rows[0]["violations"] = [requirement]
        assert summarize(rows)["gate"] == "FAIL"
        rows[0]["violations"] = []
    assert summarize([])["metrics"]["routing"]["rate"] is None
    cases = json.loads(DATASET.read_text())
    cases[0]["steps"][0]["expected"]["model"] = "wrong-model"
    dataset = tmp_path / "altered.json"
    dataset.write_text(json.dumps(cases))
    bad = await evaluate(dataset)
    assert bad["gate"] == "FAIL" and bad["overall"]["count"] == len(cases) - 1


async def test_end_to_end():
    snapshot = await demo()
    assert snapshot["requests"] == 10 and snapshot["attempts"] == 8
    assert snapshot["rejections"] == {"BUDGET_EXCEEDED": 1}
    assert snapshot["cache"]["hit_rate"] == 2 / 3
    assert snapshot["circuit_transitions"]["HALF_OPEN->CLOSED"] == 1
