# Architecture

The implemented gateway is a Python 3.12 FastAPI application. It uses mock providers and process-local state. The [enterprise blueprint](enterprise_architecture_blueprint.md) separates this reference from a proposed distributed deployment.

## Enterprise boundary

```mermaid
flowchart LR
    Client --> Auth[API key verification]
    Auth --> Context[Tenant context and policy]
    Context --> API[Immediate API]
    Context --> Jobs[Bounded job workers]
    API --> Gateway[Shared execution code]
    Jobs --> Gateway
    Gateway --> Cache[Tenant cache]
    Gateway --> Ledger[Tenant usage ledger]
    Gateway --> Providers[Mock provider adapters]
    Gateway --> Signals[Correlated traces and local metrics]
```

## Current custom API

`GET /api/v1/models` lists authorized enabled catalog entries. `POST /api/v1/chat/completions` accepts an explicit model or `auto`. See [Phase 2](phases/02_intelligent_model_routing.md) for policy and examples. This API is not fully OpenAI-compatible.

```mermaid
flowchart LR
    API[Authenticate and validate] --> Request[One submission permit]
    Request -->|Immediate| Service[Tenant and global concurrency]
    Request -->|Job| Queue[Authorize and queue]
    Queue --> Worker[Worker revalidates owner and policy]
    Worker --> Service
    Service --> Router[Task classification and policy]
    Catalog[Authorized model and provider intersection] --> Filter[Check mandatory limits]
    Router --> Filter
    Filter -->|None eligible| Error[Reject before dispatch]
    Filter -->|Eligible| Rank[Cost then quality then P95 then ID]
    Rank --> Cache{Scoped exact or semantic hit?}
    Cache -->|Hit| Envelope
    Cache -->|Miss or bypass| Permit[Acquire provider permit]
    Permit --> Circuit{Candidate healthy or probe allowed?}
    Circuit -->|Yes| Reserve{Reserve attempt resources}
    Circuit -->|No| Fallback{Eligible alternative within limits?}
    Fallback -->|Yes| Permit
    Fallback -->|No| Error
    Reserve -->|Rejected| Error
    Reserve -->|Admitted| Registry[ProviderRegistry]
    Registry --> Adapter[Selected mock adapter]
    Adapter --> Result[Normalized completion]
    Result --> Settle[Reconcile usage or retain hold]
    Settle --> Health[Update health and release provider permit]
    Health -->|Successful| Store[Cache under actual model]
    Health -->|Transient| Retry{Retry within limits?}
    Retry -->|After backoff| Permit
    Retry -->|No| Fallback
    Health -->|Terminal| Failure[Normalized failure]
    Store --> Envelope[Fresh ID, cache status and timings]
```

By default explicit requests restrict the candidate set to one model. Both paths apply identical requirements. Internal diagnostics retain the versioned decision and rejection reasons. The response reports the resolved model, provider, usage and measured adapter time.

[Phase 3](phases/03_exact_semantic_caching.md) uses a bounded, process-local LRU and filtered vector scan for public FAQs. Hits skip the provider and report zero new consumption. A verified identity and policy fingerprint bind each cache partition.

[Phase 4](phases/04_token_rate_limiting_quotas_budgets.md) isolates each tenant’s balances and reservations. Request and generation buckets refill independently. Daily holds remain tied to their UTC admission date. An adapter lookup failure releases the daily holds. After invocation, unknown usage retains them until evidence arrives.

[Phase 5](phases/05_provider_resilience.md) uses one bounded execution loop, provider-scoped breakers and independent attempt reservations. The initial request permit covers the entire loop. Cache hits never acquire circuit probes. The public response names the actual provider and reports known spend across all attempts.

[Phase 6](phases/06_multitenancy_security_async.md) binds each API key to one tenant service. Immediate and queued requests share provider capacity and the same execution pipeline. Lifespan workers own the bounded, non-durable job queue. Job results require the submitting identity.

## Provider abstraction

```mermaid
flowchart LR
    Gateway[Gateway orchestration] --> Contract[Internal provider contract]
    Contract --> Mock[Mock local]
    Contract --> A[Mock OpenAI]
    Contract --> B[Mock Anthropic]
```

Mock adapters translate payloads, usage and errors. Internal usage metadata supports accounting without exposing vendor response objects.

## Cross-cutting observability

```mermaid
flowchart LR
    Request[HTTP submission] --> Trace[OpenTelemetry parent]
    Trace --> Worker[Job child span]
    Trace --> Execution[Execution spans]
    Worker --> Execution
    Execution --> Attempt[Attempt and settlement IDs]
    Attempt --> Export[Optional console or test exporter]
    Components[Component counters and holds] --> Metrics[Operator snapshot]
    Trace --> Logs[Structured events]
    Cases[Golden cases] --> API[Isolated authenticated HTTP gateway]
    API --> Checks[Responses, calls, ledger and trace checks]
    Checks --> Gate[Mandatory evaluation gate]
```

[Phase 7](phases/07_observability_evaluation_integration.md) reports logical outcomes separately from provider attempts. IDs correlate traces and logs. Aggregation uses bounded operational dimensions. Cache hits consume a request permit and no generation resources. A reattempt always needs a fresh reservation. The [evaluation guide](../evaluation/README.md) defines the quality gate.
