# Enterprise architecture blueprint

## Implemented reference boundary

The repository runs one FastAPI process with three authenticated demonstration tenants and mock adapters. It implements the policy and accounting decisions in the diagram below. The API supports chat, authorized discovery and expiring jobs. Provider-specific payloads remain internal.

```mermaid
flowchart LR
    Clients --> API[Chat and jobs API]
    API --> Identity[Server-derived identity]
    Identity --> Tenant[Per-tenant service]
    Tenant --> Route[Authorized routing]
    Route --> Cache[Scoped response cache]
    Cache --> Execution[Bounded execution loop]
    Execution --> Ledger[Attempt ledger]
    Execution --> Mocks[Three mock adapters]
    API --> Queue[Local job queue]
    Queue --> Tenant
    Execution --> Telemetry[Traces and metrics]
    Ledger --> Telemetry
```

| Decision boundary | Invariant | Evidence |
| --- | --- | --- |
| Authentication and dispatch | Identity never comes from a chat body | Unauthorized model and disabled credential scenarios |
| Routing and cache | Only compatible authorized answers are reusable | Cross-tenant misses and incompatible intent tests |
| Admission | Daily holds and generation permits succeed together | Contended reservation tests |
| Recovery | Every replay fits policy and has an independent hold | Retry sequence, fallback and circuit tests |
| Async work | Ownership survives queueing and grants are rechecked | Foreign job access and revocation tests |
| Accounting | Ambiguous consumption remains visible | Timeout and running cancellation cases |

## Proposed enterprise deployment

The following services are design options only. None must be installed to run the project.

```mermaid
flowchart TD
    Edge[Regional edge and identity validation] --> Fleet[Stateless gateway replicas]
    Control[Versioned policy and model catalog] --> Fleet
    Fleet --> Redis[Shared admission and cache]
    Fleet --> Jobs[Durable job store and outbox]
    Jobs --> Broker[Kafka or SQS]
    Broker --> Workers[Regional worker pool]
    Workers --> Execution[Policy and inference service]
    Fleet --> Execution
    Execution --> Ledger[Durable reservation ledger]
    Execution --> Providers[Isolated provider pools]
    Providers --> Billing[Usage reconciliation]
    Billing --> Ledger
    Ledger --> Events[Sanitized usage events]
    Events --> Analytics[ClickHouse analytics]
    Fleet --> Collector[OpenTelemetry Collector]
    Workers --> Collector
    Execution --> Collector
```

### Capacity and failure analysis

Size provider concurrency from provider-backed arrival rate multiplied by attempts per request and mean attempt duration. At an illustrative 100 requests/s, 30% cache hits, 1.2 calls per miss and 2 s mean call duration, expect about 168 in-flight calls before burst headroom. Check token throughput separately. Queue age and deadline exhaustion reveal overload even when CPU is low.

A provider outage can move load to a more expensive region. Check residency, target capacity, cost, deadline and breaker status again. If no target qualifies, return a normalized rejection. A cache outage can safely degrade to misses only while inference and admission capacity remain available. Loss of authoritative authorization or financial state should deny new chargeable work.

Separate the policy control plane from the request path. Sign and version changes, deploy to a small traffic cohort, compare quality and cost against a baseline, and keep a rollback version. Emergency revocations need a fast invalidation path for in-flight jobs and cached grants.

See [production considerations](production_considerations.md) for data ownership, recovery and distributed coordination.
