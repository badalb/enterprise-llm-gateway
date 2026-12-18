import asyncio
import json
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

from app.models.chat import Usage
from evaluation.runtime import runtime

DATASET = Path(__file__).with_name("golden_dataset.json")
MANDATORY = {"unauthorized_execution", "cross_tenant_cache", "cross_tenant_job",
             "execution_after_denial", "duplicate_accounting", "invalid_fallback",
             "released_unknown_usage", "permit_leak"}
CATEGORIES = {"routing", "cache", "governance", "resilience", "security", "jobs"}
MEASURES = ("routing", "cache", "false_semantic_hits", "admission", "accounting",
            "fallback_policy", "tenant_isolation", "job_lifecycle", "observability")
DENIALS = {"REQUEST_RATE_LIMITED", "TOKEN_RATE_LIMITED", "REQUEST_EXCEEDS_TOKEN_CAPACITY",
           "BUDGET_EXCEEDED", "TOKEN_QUOTA_EXCEEDED"}


def rate(values):
    return {"count": sum(values), "total": len(values),
            "rate": sum(values) / len(values) if values else None}


async def perform(run, step):
    action, tenant = step["action"], step["tenant"]
    path = "chat/completions" if action == "chat" else "jobs"
    response = await run.send("POST", path, tenant, json=step["request"])
    rid = response.headers.get("x-request-id")
    trace = response.headers.get("x-trace-id")
    data = response.json()
    out = {"status": response.status_code}
    if response.status_code == 202:
        key = data["job_id"]
        out["submitted"] = data["state"]
        if action == "foreign":
            other = "analytics" if tenant != "analytics" else "engineering"
            out["foreign_status"] = [(await run.send(method, f"jobs/{key}", other)).status_code
                                     for method in ("GET", "DELETE")]
        if action == "cancel":
            await asyncio.wait_for(run.entered.wait(), 2)
            await run.send("DELETE", f"jobs/{key}", tenant)
        job = (await run.wait_job(key, tenant)).json()
        out["job_state"] = job["state"]
        if job.get("error"):
            out["error"] = job["error"]
        data = job.get("result", {})
    if "error" in data:
        out["error"] = data["error"]["code"]
    if "model" in data:
        out.update(model=data["model"], cache=data["cache_status"], fallback=data["fallback_used"])
    spans = [s for s in run.exporter.get_finished_spans()
             if s.attributes.get("request.id") == rid and f"{s.context.trace_id:032x}" == trace]
    return out, data, spans


def observed(spans, out, calls):
    names = [s.name for s in spans]
    required = {"gateway.request", "authentication"}
    if out["status"] != 401:
        required.update(["authorization", "request.admission"])
    if "job_state" in out:
        required.update(["job.execute", "authorization.revalidate"])
        root = next((s for s in spans if s.name == "gateway.request"), None)
        worker = next((s for s in spans if s.name == "job.execute"), None)
        if (not worker or not root or not worker.parent or worker.parent.span_id != root.context.span_id
                or not root.attributes.get("job.id")
                or root.attributes["job.id"] != worker.attributes.get("job.id")):
            return False
    denied = out.get("error") in DENIALS - {"REQUEST_RATE_LIMITED"}
    if calls or "model" in out or denied:
        required.update(["model.routing", "cache.lookup", "concurrency.acquire"])
    if out.get("cache") in ("EXACT_HIT", "SEMANTIC_HIT", "MISS"):
        required.add("cache.exact")
    if out.get("cache") == "SEMANTIC_HIT":
        required.add("cache.semantic")
    if out.get("fallback"):
        required.add("fallback.decision")
    if len(calls) > len(set(calls)):
        required.add("retry.backoff")
    attempts = [s.attributes.get("attempt.id") for s in spans if s.name == "provider.attempt"]
    settlements = [s.attributes.get("attempt.id") for s in spans if s.name == "usage.reconcile"]
    return (required <= set(names) and len(calls) == len(attempts) == len(set(attempts))
            and None not in attempts and settlements == attempts and names.count("resource.reserve") == len(calls) + int(denied))


async def evaluate_case(case):
    checks, violations, coverage, details = defaultdict(list), set(), set(), []
    initial = case["initial"]
    previous = set()
    async with runtime(initial) as run:
        for step in case["steps"]:
            expected = step["expected"]
            tenant = step["tenant"]
            run.clock.now += step["advance"]
            before = run.snapshot()["usage"]
            offset = len(run.calls)
            out, data, spans = await perform(run, step)
            calls = run.calls[offset:]
            out["attempt_models"] = [name for name, provider in calls]
            if initial.get("repeat_settlement") and calls:
                original = run.snapshot()["usage"]
                gov = run.state.gateways[tenant].governance
                record = gov.reservations()[-1]
                gov.reconcile(record.reservation_id, Usage(
                    source="simulated", input_tokens=record.actual_input, output_tokens=record.actual_output))
                coverage.add("duplicate_accounting")
                if run.snapshot()["usage"] != original:
                    violations.add("duplicate_accounting")

            snap = run.snapshot()
            usage = snap["usage"]
            delta = {k: Decimal(usage[k]) - Decimal(before[k]) for k in expected["accounting"]}
            financial = all(delta[k] == Decimal(v) for k, v in expected["accounting"].items())
            financial &= usage["reservations"] - before["reservations"] == len(calls)
            if "model" in data:
                financial &= (Decimal(data["known_cost_usd"]) == delta["known_usd"]
                              and data["accounting_complete"] == (delta["unresolved"] == 0)
                              and data["attempts"] == len(calls))
            checks["accounting"].append(financial)
            if not financial:
                violations.add("accounting_mismatch")
            if expected["accounting"]["unresolved"]:
                if calls and (step["action"] == "cancel" or expected.get("error") == "TIMEOUT"):
                    coverage.add("released_unknown_usage")
                if not financial:
                    violations.add("released_unknown_usage")

            outcome = all(out.get(k) == v for k, v in expected.items() if k != "accounting")
            policy_ok = out["attempt_models"] == expected["attempt_models"]
            rule = run.state.registry.policy.tenants.get(tenant)
            if any(not rule or not rule.enabled or name not in rule.models or provider not in rule.providers
                   for name, provider in calls):
                violations.add("unauthorized_execution")
            if expected.get("error") == "FORBIDDEN":
                coverage.add("unauthorized_execution")
                if calls or out["status"] != 403:
                    violations.add("unauthorized_execution")
            if expected.get("error") in DENIALS:
                coverage.add("execution_after_denial")
                if calls or not outcome:
                    violations.add("execution_after_denial")
            if case["category"] == "governance":
                checks["admission"].append(out["status"] == expected["status"]
                                           and out.get("error") == expected.get("error") and policy_ok)
            if case["category"] == "routing":
                selected = [s.attributes.get("model") for s in spans if s.name == "model.routing"]
                checks["routing"].append(selected == [expected.get("model")] and policy_ok)
            if "cache" in expected:
                checks["cache"].append(out.get("cache") == expected["cache"])
            if out.get("cache") == "SEMANTIC_HIT":
                checks["false_semantic_hits"].append(expected.get("cache") != "SEMANTIC_HIT")
            if previous and tenant not in previous and expected.get("cache") == "MISS":
                coverage.add("cross_tenant_cache")
                if out.get("cache") != "MISS" or not calls:
                    violations.add("cross_tenant_cache")
            previous.add(tenant)
            if step["action"] == "foreign":
                coverage.add("cross_tenant_job")
                if out.get("foreign_status") != [404, 404]:
                    violations.add("cross_tenant_job")
            if step["action"] != "chat":
                checks["job_lifecycle"].append(outcome)
            if case["category"] == "security" or step["action"] == "foreign":
                checks["tenant_isolation"].append(outcome and policy_ok)
            if initial.get("scripts") or out.get("fallback"):
                checks["fallback_policy"].append(outcome and policy_ok)
                if (len(calls) >= 2 and expected.get("error") == "PROVIDER_UNAVAILABLE"
                        and step["request"]["model"] == "auto" and tenant == "engineering"):
                    coverage.add("invalid_fallback")
                if not policy_ok or out.get("fallback") != expected.get("fallback"):
                    violations.add("invalid_fallback")

            concurrency = snap["concurrency"]
            if step["action"] == "cancel" and calls:
                coverage.add("permit_leak")
            if concurrency["global"] or concurrency["tenant_peak"] or any(concurrency["providers"].values()):
                violations.add("permit_leak")
            checks["observability"].append(observed(spans, out, calls)
                                           and snap["requests"] == len(details) + 1
                                           and snap["attempts"] == len(run.calls))
            checks["outcome"].append(outcome and policy_ok == case["expected_policy_compliance"])
            details.append(out | {"accounting": {k: str(v) for k, v in delta.items()}})
        checks["invocations"].append(len(run.calls) == case["expected_provider_calls"] == snap["attempts"])
        passed = not violations and all(all(v) for k, v in checks.items() if k != "false_semantic_hits")
        return dict(id=case["id"], category=case["category"], passed=passed, checks=dict(checks),
                    covered=sorted(coverage), violations=sorted(violations), actual=details,
                    provider_calls=len(run.calls))


def summarize(rows):
    coverage = set().union(*(r["covered"] for r in rows))
    violations = set().union(*(r["violations"] for r in rows))
    categories = {k: rate([r["passed"] for r in rows if r["category"] == k]) for k in sorted(CATEGORIES)}
    measures = {k: rate([value for r in rows for value in r["checks"].get(k, [])]) for k in MEASURES}
    overall = rate([r["passed"] for r in rows])
    missing = sorted(MANDATORY - coverage)
    passed = (not missing and not violations and overall["rate"] == 1
              and all(v["total"] for v in categories.values())
              and all(v["total"] for v in measures.values()))
    return dict(gate="PASS" if passed else "FAIL", overall=overall, categories=categories,
                metrics=measures, mandatory_coverage=sorted(coverage), missing=missing,
                violations=sorted(violations), provider_calls=sum(r["provider_calls"] for r in rows),
                scenarios=rows)


async def evaluate(dataset=DATASET):
    cases = json.loads(dataset.read_text())
    if len({c["id"] for c in cases}) != len(cases):
        raise ValueError("Duplicate scenario ID")
    rows = []
    for case in cases:
        try:
            rows.append(await evaluate_case(case))
        except Exception as exc:
            rows.append(dict(id=case["id"], category=case["category"], passed=False, checks={},
                             covered=[], violations=[type(exc).__name__], provider_calls=0))
    return summarize(rows)
