"""Run with python -m scripts.demo. All traffic uses the authenticated ASGI API."""
import asyncio
import json

from app.observability.usage import usage_report
from evaluation.runtime import runtime


async def demo():
    config = {
        "limits": {"analytics": {"daily_budget_usd": "0.000030"}},
        "resilience": {"failure_threshold": 2, "cooldown": 10},
        "scripts": {"mock-local": ["PROVIDER_UNAVAILABLE", "PROVIDER_UNAVAILABLE"]},
    }
    async with runtime(config) as run:
        async def chat(text, tenant="engineering", model="auto", expected=200):
            response = await run.send("POST", "chat/completions", tenant, json={
                "model": model, "messages": [{"role": "user", "content": text}], "max_output_tokens": 8,
            })
            data = response.json()
            print(tenant, response.status_code, {k: data[k] for k in (
                "model", "cache_status", "attempts", "fallback_used", "known_cost_usd",
                "accounting_complete", "error") if k in data})
            assert response.status_code == expected
            return data

        for text, status in [("What is ML?", "MISS"), ("What is ML?", "EXACT_HIT"),
                             ("Can you explain machine learning?", "SEMANTIC_HIT")]:
            data = await chat(text)
            assert data["cache_status"] == status and data["model"] == "mock-medium"
        await chat("Hello world", "customer-support", "mock-large", 403)
        await chat("Hello world", "analytics")
        assert (await chat("Hello world", "analytics", expected=429))["error"]["code"] == "BUDGET_EXCEEDED"
        first = await chat("Hello world")
        assert first["fallback_used"] and first["attempts"] == 3
        skipped = await chat("Hello world")
        assert skipped["fallback_used"] and skipped["attempts"] == 1
        run.clock.now += 10
        assert (await chat("Hello world"))["model"] == "mock-small"
        service = run.state.gateways["engineering"]
        breaker = service.executor.circuit(service.models.resolve("mock-small"))
        print("Circuit:", list(breaker.transitions))
        assert [s.value for _, s in breaker.transitions] == ["CLOSED", "OPEN", "HALF_OPEN", "CLOSED"]

        submitted = await run.send("POST", "jobs", json={
            "model": "auto", "messages": [{"role": "user", "content": "Write a Python function"}],
            "max_output_tokens": 8,
        })
        assert submitted.status_code == 202
        key = submitted.json()["job_id"]
        foreign = await run.send("GET", f"jobs/{key}", "analytics")
        job = (await run.wait_job(key, "engineering")).json()
        assert foreign.status_code == 404 and job["state"] == "SUCCEEDED"
        print("Job:", submitted.status_code, job["state"], "foreign read:", foreign.status_code)
        trace_id = submitted.headers["x-trace-id"]
        spans = [s for s in run.exporter.get_finished_spans() if f"{s.context.trace_id:032x}" == trace_id]
        call = next(s for s in spans if s.name == "provider.attempt")
        assert call.attributes["job.id"] == key
        assert call.attributes["request.id"] == job["result"]["request_id"]
        print("Job trace:", trace_id, dict(call.attributes))
        print("Spans:", [s.name for s in spans])
        for name, gateway in run.state.gateways.items():
            print(name, usage_report([gateway]))
        snapshot = run.snapshot()
        assert len(run.calls) == snapshot["attempts"]
        print(json.dumps(snapshot, indent=2))
        return snapshot


if __name__ == "__main__":
    asyncio.run(demo())
