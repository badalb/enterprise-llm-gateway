# Production considerations

The implemented gateway is a single-process learning reference with mock inference, local counters, local trace export and ephemeral jobs. Everything below describes deployment work outside the repository. See the [enterprise blueprint](enterprise_architecture_blueprint.md) for topology.

## Redis and Lua admission

For horizontally scaled replicas, share weighted token buckets and daily holds. A Lua operation can read server time, refill buckets, check all applicable limits, reject or commit, and deduplicate reservation IDs. Validate all inputs before mutation. Put keys for one atomic operation in the same Redis Cluster hash slot using a trusted scope tag. Separate global limits may need another coordinator or partitioned capacity grants. Choose a conservative response to coordination failures and test clock skew, failover and hot keys.

## Redis exact and semantic caching

Keep canonical SHA-256 keys, bounded TTLs and explicit authorization partitions. Store answer records in Redis and index embeddings with a compatible vector search capability. Apply tenant, ACL, model, prompt, schema and corpus filters before retrieval, then recheck authority, intent and freshness before serving. Tie vector deletion to record invalidation. Prevent cache stampedes with scoped single-flight and expiring leases. Review poisoning, retention and data residency before storing any content.

## Durable financial accounting

Persist append-only reservation, settlement and adjustment events in a transactional ledger. Give each attempt a unique idempotency key. Keep admission window, model price version, provider reference and usage source. Use integer minor units with enough precision or fixed-point decimals. Reconcile late reports with provider statements. Quarantine discrepancies and retain unknown charges through timeouts and UTC rollover. Redis balances can accelerate admission but need reconstruction from the ledger. An analytics replica must never authorize spend.

## Durable asynchronous work

Atomically store an owner-scoped job and outbox entry. Publish a reference to Kafka or SQS. Reauthorize on dequeue, deduplicate redeliveries, lease work and persist transitions. Use dead-letter handling and bounded retries. Resolve the failure window between remote execution and local commit using provider idempotency or reconciliation. Encrypt payloads and results, apply deletion deadlines and audit access. Cancellation requires downstream cooperation.

## Bulkheads, breakers and scaling

Separate provider-specific queues, connection pools and concurrency budgets. Keep permits out of backoff. Coordinate distributed limits with leases, expirations and fencing. A shared circuit breaker may reduce the number of recovery probes but can spread a regional failure. Scope health by provider, deployment and region. Keep throttling separate from unavailability. Scale gateway and worker replicas independently using queue age, in-flight attempts, token throughput and tail latency. Partition by tenant where fairness or residency requires it.

## Observability and usage analytics

Export sampled traces through an authenticated OpenTelemetry Collector. Scrub sensitive fields before export. Expose low-cardinality Prometheus counters and latency histograms for request success, attempts, queue delay, throttling, cost uncertainty and recovery. Aggregate histogram buckets across replicas before calculating percentiles. Avoid averaging per-replica percentiles. Restrict access to traces and use bounded retention.

Publish sanitized, versioned usage events from a transactional outbox to Kafka. Deduplicate by attempt and event version before loading ClickHouse. Keep late corrections and usage source visible. Monitor consumer lag and reconcile daily totals against the financial ledger. Never use prompt text, credentials or user identifiers as metric labels.

## Enterprise identity and secrets

Replace demonstration keys with verified workload identity or OIDC tokens. Validate issuer, audience, expiry and key rotation. Map verified claims to server-managed model, provider, region and tool grants. Use a secret manager for short-lived credentials and separate administration from inference privileges. Apply PII detection, prompt-injection controls and independent tool authorization before acting on model output. Audit changes and test immediate revocation against queued work.

## Multi-region deployment and disaster recovery

Define residency boundaries for prompts, embeddings, traces, backups and model endpoints. Use one authoritative ledger writer per scope or explicitly partition spend across regions. Fence the old writer before promotion. Stop new billable work when the remaining global allowance cannot be verified. Avoid transferring requests to prohibited regions during an outage.

Agree recovery point and recovery time objectives separately for ledger, jobs and caches. Back up encrypted policy and ledger records, test point-in-time restore and replay outbox events idempotently. Reconcile in-flight calls before resuming admission. Rebuild disposable caches from authorized inputs and test cold-start load. Exercise regional evacuation, credential compromise and delayed billing through regular recovery drills.
