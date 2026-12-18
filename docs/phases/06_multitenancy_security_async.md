# Phase 6 — Multi-tenancy, security and asynchronous execution

The gateway serves authenticated clients through immediate completion and queued job APIs. Both paths share the same routing, caching, governance, retry and provider code. All state is local to one process. Only mock inference runs.

## Multi-tenant architecture

```mermaid
flowchart TD
    Client --> Size[Bound request size]
    Size --> Auth[Verify API key]
    Auth --> Context[Immutable tenant context]
    Policy[Tenant registry and global limits] --> Context
    Context --> Immediate[Immediate completion]
    Context --> Queue[Bounded FIFO]
    Queue --> Workers[Worker pool and policy recheck]
    Immediate --> Service[Tenant GatewayService]
    Workers --> Service
    Service --> Catalog[Authorized model and provider intersection]
    Service --> Cache[Isolated cache]
    Service --> Ledger[Isolated quota, budget and reservations]
    Service --> Slots[Shared provider concurrency limits]
    Slots --> Providers[Mock adapters]
    Workers --> Results[Owner-scoped expiring results]
```

### Authentication and authorization

Authentication resolves one `X-API-Key` to a server-created, immutable context containing tenant, principal, authorization scope and policy revision. The registry compares SHA-256 digests with a constant-time comparison. Each demo tenant has one principal. Use independently generated high-entropy keys. Missing, duplicate-header, unknown or disabled credentials return 401. A blank environment value disables that tenant's API access. Duplicate configured credentials, missing tenant definitions, invalid policies and unknown model or provider identifiers fail startup.

Authorization limits discovery, explicit requests, automatic selection and fallback to enabled models in both allowlists. Explicit access outside a grant returns 403. Routing still applies global capability, quality, latency, context and cost checks. Caller-supplied tenant body fields are invalid and tenant headers have no authority. The public `GET /health` returns only process status. Generate clients from this custom API's schema with care. It is not fully OpenAI-compatible.

[tenants.json](../../configs/tenants.json) supplies the following demo settings. Rate columns show capacity and refill per second.

| Tenant | Models | Requests | Tokens | Daily tokens | Daily USD | Concurrent | Cache | Fallback |
| --- | --- | ---: | ---: | ---: | ---: | ---: | --- | --- |
| engineering | small, medium, large | 120 / 10 | 65,536 / 4,096 | 1,000,000 | 5 | 6 | Exact and semantic | Yes |
| customer-support | small, medium | 60 / 5 | 32,768 / 2,048 | 300,000 | 1 | 3 | Exact and semantic | No |
| analytics | medium, large | 30 / 2.5 | 32,768 / 2,048 | 500,000 | 3 | 2 | Exact | Yes |

Global governance ceilings cap tenant limits. Global cache switches can only be narrowed. Explicit selection stays pinned unless the global policy permits fallback and the tenant also permits it. A tenant may still retry the same provider when fallback is off.

Each service owns its cache, counters, accounting windows, circuit state and execution history. Cache keys and semantic partitions bind the tenant, principal, scope, policy fingerprint and existing model, generation, prompt and context metadata. The ledger records the trusted tenant name. A shared provider bulkhead limits simultaneous calls across all tenants.

## Execution and backpressure

```mermaid
flowchart TD
    A[Authenticate and validate] --> B[Charge one incoming permit]
    B --> C{Job submission?}
    C -->|Yes| D[Authorize and validate route]
    D --> E{Queue space?}
    E -->|No| F[503 QUEUE_FULL]
    E -->|Yes| G[202 with server UUID]
    G --> H[Worker rechecks principal and policy revision]
    H --> I[Acquire tenant then global slots]
    C -->|No| I
    I --> J[Authorize route and check cache]
    J -->|Hit| K[Complete without generation]
    J -->|Miss or bypass| L[Acquire provider slot and check circuit]
    L --> M[Reserve attempt and invoke adapter]
    M --> N[Reconcile and release provider slot]
    N -->|Retry or fallback| O[Apply retry policy outside provider slot]
    O --> L
    N -->|Done| K
    K --> P[Release request slots and return or retain result]
```

Async I/O lets other coroutines run during awaits. Immediate clients still wait for their answer. A job client receives a job ID before execution and can poll later. The FastAPI lifespan starts three workers. Each owns at most one running child task. The queue holds 32 additional requests. A full queue rejects new submissions. Queueing never reserves generation tokens or money. A submission consumes its incoming request permit once, even if the queue is full. Polls and cancellations do not consume generation or chat request permits.

Tenant slots are acquired before global slots so one tenant waiting on its own limit cannot occupy global capacity. The default global cap is 12. Each provider allows four concurrent attempts. Acquisition waits up to 500 ms, bounded by the remaining execution deadline. Overload returns 503 OVERLOADED. Deadline exhaustion returns 504 TIMEOUT. Partial acquisitions unwind in reverse order. Request slots cover retries while provider slots are released before backoff. For queued jobs the execution deadline starts at worker dispatch. Queue time is separate.

## Job lifecycle and ownership

```mermaid
stateDiagram-v2
    [*] --> QUEUED
    QUEUED --> RUNNING
    QUEUED --> CANCELLED
    RUNNING --> SUCCEEDED
    RUNNING --> FAILED
    RUNNING --> CANCELLED
```

Only the exact owner context can read or cancel a job. Missing, expired and inaccessible IDs all return 404 JOB_NOT_FOUND. Each operation authenticates again. The worker rechecks the current registry against the submission context and runs routing again. Policy drift fails closed. Policies and environment credentials load at startup. Restart to adopt file edits. There is no hot reload of security policy.

Queued cancellation immediately frees a queue position. Running cancellation is best effort. DELETE may report RUNNING until cancellation propagates. Poll for a terminal state. After dispatch, local cancellation cannot guarantee that upstream generation stopped. Unknown usage retains its original daily holds. Shutdown cancels queued and active jobs and awaits workers. A process exit loses all jobs, accounting and results.

Terminal records drop the input request and retain the result or safe failure code. At most 100 terminal records are kept across tenants. Results expire after 300 seconds with lazy cleanup on manager operations. Earlier eviction is possible under pressure. A shared FIFO can still cause head-of-line blocking.

## API examples

Follow the [root setup](../../README.md) first. From the same shell with the exported credentials, run these examples.

```sh
base=http://127.0.0.1:8000/api/v1
auth="X-API-Key: $GATEWAY_ENGINEERING_KEY"
body='{"model":"mock-medium","messages":[{"role":"user","content":"What is ML?"}]}'
curl -s -H "$auth" "$base/models"
curl -s -H "$auth" -H 'Content-Type: application/json' -d "$body" "$base/chat/completions"
job_id=$(curl -fsS -H "$auth" -H 'Content-Type: application/json' -d "$body" "$base/jobs" |
  python -c 'import json,sys; print(json.load(sys.stdin)["job_id"])')
curl -s -H "$auth" "$base/jobs/$job_id"
curl -i -H "X-API-Key: $GATEWAY_ANALYTICS_KEY" "$base/jobs/$job_id"
curl -s -X DELETE -H "$auth" "$base/jobs/$job_id"
```

The first poll may already show SUCCEEDED because the adapters are local. DELETE preserves completed jobs. The analytics read returns 404. For deterministic cancellation and overload scenarios run `python -m pytest tests/test_tenants_jobs.py -q`. The tests hold provider execution with asyncio events.

## Security and production considerations

The gateway caps POST bodies at 128 KiB including chunked input and allows up to 64 messages. These limits complement model context checks. Errors omit request bodies and exception text. Structured `gateway.audit` log records contain event, outcome and server-derived identity fields. Enable INFO to collect them. Avoid recording header values, prompts, generated text or credentials in access logs, traces or exception reports. Mock adapters echo input in responses, so use synthetic data.

Authentication does not prevent prompt injection. Keep retrieved content separate from system instructions, check tool authorization at execution, and apply PII masking before external processing or persistence where required. A model must never grant its own privileges.

For enterprise identity, verify signed OIDC access tokens against trusted issuers and audiences, map claims to server-managed grants and enforce revocation. Rotate credentials through a secret manager. For durable jobs, persist owner, state and encrypted results in a transactional store, publish IDs via Kafka or SQS, and use idempotent workers with leases and recovery for duplicate delivery. Coordinate distributed concurrency with expiring leases, fencing and atomic admission. Plan fair scheduling and per-tenant retention. None of these external services run here.

## Interview questions

1. **Why carry a trusted context instead of a tenant header?** The caller controls headers. The server maps the verified credential to the grants used by routing, accounting, cache and job ownership.
2. **Why reauthorize queued work?** Access may change during queueing. Recheck before dispatch so a stale grant cannot trigger inference.
3. **Why release provider permits before backoff?** Sleeping retries would otherwise consume capacity needed by unrelated healthy calls.
4. **Why return 404 to another tenant?** A uniform missing-resource response prevents the API from confirming the existence of another tenant's job.
5. **What happens when a running job is cancelled?** The local task unwinds its permits. Potentially billable work stays unresolved until reliable usage evidence arrives.
