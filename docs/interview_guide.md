# Enterprise LLM gateway interview guide

## Phase 0 — Service boundary

1. **What does a healthy gateway prove?** The health handler can respond. Dependency readiness, budget availability and model quality need their own signals.
2. **Why validate settings at startup?** Unsupported modes or malformed allowlists should fail before traffic reaches the service.
3. **Why separate public and provider contracts?** Clients keep a stable interface when a provider changes formats, capabilities or error codes.

## Phase 1 — Provider abstraction

4. **Where do Adapter and Strategy apply?** Adapters translate payloads and errors. The protocol lets the executor select any registered implementation.
5. **Why separate provider and model registries?** Many differently priced deployments can share one adapter.
6. **Why represent missing usage explicitly?** Zero indicates a measured absence of consumption. Unknown usage requires reconciliation.

## Phase 2 — Routing

7. **Why filter before ranking?** No price advantage can compensate for an unauthorized model or insufficient context.
8. **How do you rank ties reproducibly?** Prefer higher workload quality, then lower estimated P95, then ascending model ID.
9. **How do you validate routing quality?** Replay representative labeled tasks, compare cost and task success against a fixed baseline, and investigate regressions by workload.

## Phase 3 — Caching

10. **What belongs in an exact cache key?** Trusted scope, ordered conversation, resolved model and configuration, generation settings, schema, policy and context versions.
11. **When does semantic reuse become unsafe?** Negation, time, identity and intent can change answers despite similar wording. Filter compatibility first and bypass uncertain inputs.
12. **How does provider prompt caching differ?** A provider can reuse prefix computation while still generating and billing. A gateway response hit skips invocation.

## Phase 4 — Governance

13. **Why have two token buckets?** Request permits protect gateway work. Weighted generation permits protect inference capacity.
14. **How do you avoid racing reservations?** Check balances and commit all debits under one atomic operation. Release the lock before network I/O.
15. **What happens at midnight?** New admissions use the new UTC window. Late settlements update the original reservation's window and rates.

## Phase 5 — Resilience

16. **Why bound attempts globally and per provider?** One cap limits total amplification. The other leaves room for independent alternatives.
17. **Why distinguish rate limiting from an outage?** A provider can serve others while enforcing one account's limits. Respect its retry window separately from circuit health.
18. **When is fallback unsafe?** After ambiguous side effects, a timeout or partial streamed output, replay can duplicate work, charges or content.

## Phase 6 — Security and asynchronous work

19. **How does tenant identity survive queuing?** Store a server-derived owner and policy revision. Revalidate grants before dispatch and every job operation.
20. **Why release provider permits during backoff?** A sleeping retry should leave capacity available to unrelated calls.
21. **What does cancellation guarantee?** A local task can stop and release permits. The provider may still finish and bill. Preserve uncertain holds.

## Phase 7 — Observability and evaluation

22. **How can success hide rising costs?** More retries and expensive fallbacks can maintain success while increasing calls per request. Inspect both the request trace and attempt ledger.
23. **How would you investigate a slow job?** Join the submission and worker spans. Separate queue time, permit waits, cache lookup, provider time and backoff.
24. **Why require mandatory coverage?** A suite without any tenant-isolation examples could score perfectly on the remaining cases. Missing evidence must fail the gate.

## System design interview

**Design an enterprise multi-tenant LLM Gateway supporting intelligent routing, semantic caching, token-aware rate limiting, financial budgets, provider resilience, asynchronous execution and observability.**

### 1. Clarify requirements

Ask about tenant count, peak traffic, prompt and output sizes, latency objectives, allowed regions, provider quotas, quality requirements, data retention, cancellation and tolerance for cost uncertainty. Separate interactive deadlines from batch completion targets. Define the threat model and identify actions that cannot be repeated safely.

### 2. Draw the architecture

Use the [blueprint](enterprise_architecture_blueprint.md). Put identity verification and a versioned policy snapshot at the edge of stateless replicas. Share an execution service between interactive traffic and durable workers. Separate catalog, cache, admission, financial ledger, provider pools and telemetry. Give the policy control plane a rollout and rollback mechanism.

### 3. Trace a request

Authenticate and authorize, charge one request permit, then select an eligible model. Search only compatible cache entries. A miss requires a healthy target and a fresh atomic reservation. Execute within a deadline. Reconcile known usage or retain the hold. Revalidate alternatives, settle every attempt separately and cache only complete answers under the actual successful model. A job gets an owner-scoped ID and a worker rechecks authorization before using the same path.

### 4. Estimate capacity

For 500 requests/s, a 40% hit rate over all traffic and 1.1 attempts per miss, plan for 330 calls/s. At two seconds mean provider duration, that is about 660 concurrent calls before headroom. At 1,000 tokens per call, the workload uses about 330,000 tokens/s. Validate provider quotas and cost at both peak and sustained load. Apply queue limits and fairness before saturation.

### 5. Defend trade-offs and failure handling

| Failure or trade-off | Response |
| --- | --- |
| More semantic hits versus incorrect reuse | Tighten eligibility and evaluate false hits by task before lowering thresholds. |
| Redis unavailable | Bypass disposable caching when capacity permits. Deny new chargeable work if admission state cannot be verified. |
| Provider outage | Bound attempts, open a regional circuit, and check alternative quality, residency and price before dispatch. |
| Timeout after dispatch | Preserve the hold, correlate with billing and avoid blind replay. |
| Worker crash after provider success | Recover leased work, check idempotency and settlement evidence before issuing another call. |
| Cross-region failover | Fence old ledger ownership and enforce residency during promotion. |

### 6. Secure and verify

Use workload identity, least-privilege model and tool grants, short-lived secrets and encrypted storage. Treat retrieved content as untrusted. Minimize prompt retention and sanitize logs. Define SLOs for successful outcomes, tail latency and queue age. Monitor unresolved spend, unauthorized access, false semantic hits and retry amplification. Require deterministic regression checks, safety gates, real workload evaluation and staged rollout. Explain which controls are demonstrated locally and which need distributed infrastructure.
