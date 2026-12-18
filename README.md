# enterprise-llm-gateway

[![Gateway CI](https://github.com/badalb/enterprise-llm-gateway/actions/workflows/ci.yml/badge.svg)](https://github.com/badalb/enterprise-llm-gateway/actions/workflows/ci.yml)

A Python 3.12 reference for senior engineers and architects designing multi-tenant LLM infrastructure. Follow one authenticated request through model selection, cache reuse, cost admission, recovery and accounting. The gateway runs locally with deterministic mock providers and no external infrastructure. Its API is custom and only partially resembles OpenAI's chat API.

All eight learning phases are implemented and validated locally. This project is a teaching system. It has no production deployment, durable accounting or live inference.

## Enterprise use cases

- **Engineering** uses automatic routing to select models for code generation and reasoning under quality and spend constraints.
- **Customer support** reuses approved public FAQ answers while restricting model access and disabling fallback.
- **Analytics** submits background work under an independent budget and uses exact-only caching.

## Traditional API gateway versus LLM gateway

| Concern | Traditional API gateway | LLM-specific decision |
| --- | --- | --- |
| Routing | Path, service and health | Workload quality, capabilities, context, price and estimated latency |
| Admission | Request rate and concurrency | Weighted token bursts, UTC quotas and per-attempt financial reservations |
| Caching | HTTP identity and freshness | Authorized prompt identity, semantic compatibility and intent |
| Recovery | Timeouts and retries | Duplicate inference costs, uncertain consumption and fallback eligibility |
| Measurement | HTTP errors and latency | Logical outcomes, provider attempts, known cost and unresolved holds |

## Architecture and request lifecycle

```mermaid
flowchart TD
    Client --> API[FastAPI validation and authentication]
    API --> Tenant[Tenant context and policy]
    Tenant --> Request[One incoming permit]
    Request -->|Immediate| Capacity[Tenant and global concurrency]
    Request -->|Background| Queue[Bounded queue and workers]
    Queue --> Recheck[Revalidate owner and policy]
    Recheck --> Capacity
    Capacity --> Route[Authorized model routing]
    Route --> Cache{Exact or semantic hit?}
    Cache -->|Yes| Response[Return or retain result]
    Cache -->|Miss or bypass| Provider[Provider permit and circuit check]
    Provider --> Reserve{Atomic token and budget admission}
    Reserve -->|Denied| Error[Safe normalized failure]
    Reserve -->|Allowed| Adapter[Mock adapter with deadline]
    Adapter --> Ledger[Reconcile or retain hold]
    Ledger -->|Complete| Store[Cache using actual model]
    Store --> Response
    Ledger -->|Transient| Recover[Bounded retry or eligible fallback]
    Provider -->|Open| Recover
    Recover -->|Recheck limits| Provider
    Recover -->|Exhausted| Error
    Ledger -->|Terminal error| Error
    API -.-> Telemetry[OpenTelemetry and structured logs]
    Ledger -.-> Metrics[Usage and operational metrics]
    Queue -.-> Telemetry
```

1. Verify the key and resolve server-controlled grants. An accepted background job returns HTTP 202 and reuses its original request permit.
2. Filter unauthorized or unsuitable models. Rank eligible models by cost, quality, P95 and ID. Explicit selections stay pinned by default.
3. Search exact and then compatible semantic entries for eligible public FAQs. Hits get a new request ID and zero new provider usage.
4. Check capacity and provider health. Reserve estimated input plus maximum output tokens and cost before each attempt.
5. Settle reported usage at the original prices and accounting date. Retain uncertain holds. Release provider slots before backoff.
6. Return the actual model, attempts, known subtotal and accounting completeness. Join traces by request, job and attempt IDs.

See [architecture](docs/architecture.md), [enterprise blueprint](docs/enterprise_architecture_blueprint.md) and [production considerations](docs/production_considerations.md).

## Installation and verification

Use Python 3.12 on macOS or Linux. Run from the repository root. Dependencies include FastAPI, Uvicorn, Pydantic v2, pydantic-settings, asyncio, OpenTelemetry API and SDK, HTTPX and pytest.

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m pytest -q
python -m evaluation.run_evaluation
python -m scripts.demo
```

The last three commands generate ephemeral demonstration keys. They require no running server or provider credentials. The evaluator writes [evaluation/report.json](evaluation/report.json) and returns a nonzero exit status on failure. [Evaluation methodology](evaluation/README.md) describes the checks, denominators and missing-coverage rule.

### Local validation results

| Check | Observed result |
| --- | --- |
| Complete pytest suite | 149 passed |
| Golden scenarios | 33/33 passed, 47 execution steps, 41 provider calls |
| Mandatory quality gate | PASS, 8/8 checks covered, zero violations |
| End-to-end demonstration | 10 logical outcomes, 8 successes, 2 intended policy denials, 8 provider calls |
| Cache demonstration | 1 exact hit, 1 semantic hit, 1 miss and 6 bypasses |

The demo measured 31 simulated settled tokens and USD 0.000067 of known mock cost. Three unresolved holds retained 30 estimated tokens and USD 0.0000078. Prices and benchmarks are fictional. CI runs the tests and gate on Python 3.12. The badge reflects the remote workflow once published.

## Configure authentication and run the API

Generate distinct local keys and keep the commands in the same shell. Alternatively use the ignored `.env` file with the variable names in [.env.example](.env.example). An unset key disables access for that tenant. Enable optional console spans with `GATEWAY_TRACE_CONSOLE=true` before startup.

```sh
export GATEWAY_ENGINEERING_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
export GATEWAY_CUSTOMER_SUPPORT_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
export GATEWAY_ANALYTICS_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 &
gateway_pid=$!
```

Wait for startup. The public health check returns `{"status":"ok"}`. Every business operation requires `X-API-Key`.

```sh
base=http://127.0.0.1:8000/api/v1
auth="X-API-Key: $GATEWAY_ENGINEERING_KEY"
curl -s http://127.0.0.1:8000/health
curl -s -H "$auth" "$base/models"
body='{"model":"auto","messages":[{"role":"user","content":"What is ML?"}]}'
curl -i -H "$auth" -H 'Content-Type: application/json' -d "$body" "$base/chat/completions"
```

Repeat for an exact hit. Change the question to `Can you explain machine learning?` for a semantic hit. Set `"cache_bypass":true` for a fresh call. Check `X-Trace-ID` and `X-Request-ID` in the response headers. Use synthetic prompts because mocks echo input.

### Background job

```sh
job_id=$(curl -fsS -H "$auth" -H 'Content-Type: application/json' -d "$body" "$base/jobs" |
  python -c 'import json,sys; print(json.load(sys.stdin)["job_id"])')
curl -s -H "$auth" "$base/jobs/$job_id"
curl -i -H "X-API-Key: $GATEWAY_ANALYTICS_KEY" "$base/jobs/$job_id"
curl -s -X DELETE -H "$auth" "$base/jobs/$job_id"
kill "$gateway_pid"
```

A foreign read returns 404. Cancellation is best effort and preserves completed results. The queue, job history and all financial state disappear on restart.

## Project structure

| Path | Responsibility |
| --- | --- |
| `app/main.py`, `app/core/`, `app/models/` | Application factory, settings, API contracts and catalog |
| `app/gateway/`, `app/providers/`, `app/routing/` | Execution pipeline, adapters and model selection |
| `app/caching/`, `app/governance/`, `app/resilience/` | Reuse, admission, settlement and recovery |
| `app/security/`, `app/execution/`, `app/observability/` | Tenant access, worker pool, traces and metrics |
| `configs/` | Startup-validated JSON policies and fictional model benchmarks |
| `tests/`, `evaluation/`, `scripts/` | Unit and integration tests, golden gate and demonstration |
| `docs/` | Architecture decisions, interview questions and phase guides |

## Learning path

0. [Project scaffolding](docs/phases/00_project_scaffolding.md)
1. [Unified provider abstraction](docs/phases/01_provider_abstraction.md)
2. [Intelligent model routing](docs/phases/02_intelligent_model_routing.md)
3. [Exact and semantic caching](docs/phases/03_exact_semantic_caching.md)
4. [Token rate limiting, quotas and budgets](docs/phases/04_token_rate_limiting_quotas_budgets.md)
5. [Provider fallback, circuit breakers and retries](docs/phases/05_provider_resilience.md)
6. [Multi-tenancy, security and asynchronous execution](docs/phases/06_multitenancy_security_async.md)
7. [Observability, evaluation and integration](docs/phases/07_observability_evaluation_integration.md)

Finish with the [learning summary](docs/learning_summary.md) and [24 interview questions and complete system design exercise](docs/interview_guide.md).

## Limitations and future enhancements

Run one process. Semaphores, caches, counters, job records and breakers are not coordinated across replicas. Word-based token counts, rule-based classification and mock embeddings support deterministic tests. Real providers need calibrated tokenizers, workload evaluation and billing reconciliation. Timeout or cancellation cannot guarantee remote work stopped. The current system has one demonstration principal per tenant and no streaming or durable job delivery.

Potential extensions include enterprise identity, durable accounting, regional provider pools, shared Redis admission, durable workers and protected telemetry export. The blueprint discusses these as proposed work.
