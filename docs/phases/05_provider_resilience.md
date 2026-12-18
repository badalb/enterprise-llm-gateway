# Phase 5 — Provider resilience

A retry gives the same adapter another chance after a transient failure. Fallback selects a different eligible model. A circuit breaker remembers recent failures across requests and withholds traffic while a provider recovers. The gateway owns one attempt loop. Adapters do not retry internally.

## Request workflow

```mermaid
flowchart TD
    A[Validate and take one incoming permit] --> B[Route and check cache]
    B -->|Hit| C[Return with zero attempts]
    B -->|Miss or bypass| D[Check deadline and candidate eligibility]
    D --> E{Circuit admits call?}
    E -->|No| F{Eligible alternative?}
    E -->|Yes| G{Reserve attempt resources}
    G -->|Denied| H[Return governance error]
    G -->|Admitted| I[Await provider with remaining time limit]
    I --> J[Settle usage and update health]
    J -->|Success| K[Cache under actual model and return]
    J -->|Terminal failure| L[Return normalized error]
    J -->|Transient| M{Retry fits limits?}
    M -->|Yes| N[Sleep with jitter]
    N --> D
    M -->|No| F
    F -->|Yes| D
    F -->|No| L
```

## Retry policy and deadlines

[The policy](../../configs/resilience_policy.json) permits four total calls and two per provider, including the first call. Provider unavailability and upstream throttling are the only configurable retry categories. Validation errors, authentication failures, policy denials, local rate limits, exhausted budgets and malformed replies stop execution. Timeouts are ambiguous and terminal. Tool-capable requests and trusted side-effect flags disable replay after invocation.

Full jitter samples uniformly from zero to `min(max_backoff, initial_backoff × 2^(failures - 1))`. Defaults are 50 ms initial and 500 ms maximum. A provider Retry-After is a lower bound, even above that cap. When waiting would exceed the remaining time, the gateway can try a different eligible provider immediately. It does not shorten a required wait to retry that provider.

A monotonic five-second deadline starts at gateway entry. Routing, cache lookup, earlier attempts and backoff reduce remaining time. Each adapter call gets the smaller of two seconds and the remainder. Sleep and provider awaits are bounded. Synchronous local operations are cooperative deadline checks. Real adapters should propagate the remaining time into transport timeouts. Local task cancellation or timeout cannot guarantee that upstream computation or billing stopped.

## Circuit transitions and provider isolation

| State | Admission and transition |
| --- | --- |
| CLOSED | Admit calls. Success resets the streak. Five consecutive health failures open the circuit. |
| OPEN | Skip provider calls and reservations. After 30 seconds the next caller enters HALF_OPEN. |
| HALF_OPEN | One concurrent probe by default. Success closes the circuit. A health failure starts a new cooldown. |

Timeout and unavailability count toward health failures. Throttling affects pacing separately. Cache hits, validation failures and admission denials add no health failures. A neutral outcome releases its probe slot. A lock protects probe counts and transitions. An epoch prevents a late result from a previous state from closing a newly opened circuit. No lock spans an await.

Default failure domains cover a provider. Set `failure_domain` to `provider_model` when failures are deployment-specific. Per-provider attempt limits still apply across models. The process retains the latest 64 transition timestamps per breaker.

## Fallback and accounting

Auto routing uses the Phase 2 ranked eligible set, preferring alternatives outside the primary provider. Explicit model requests retain their selected model unless `explicit_fallback` is enabled server-side. Before each call the router rechecks enabled status, capabilities, context, output, workload quality, estimated latency and cost. Phase 6 also filters candidates by tenant allowlists. An exhausted or open candidate cannot send the request back to a previous candidate. If all circuits are unavailable the gateway returns PROVIDER_UNAVAILABLE. Otherwise a terminal failure preserves its normalized category.

Every dispatched attempt takes generation permits and its own daily quota and budget hold. One request ID links all attempts. The unique reservation ID serves as the attempt ID. A confirmed lookup failure releases the hold. Known usage on failed calls counts toward spend. Unknown or partial usage retains its hold, including cancellation after dispatch. No downgrade bypasses a budget rejection. A fallback answer is stored only under its actual provider, model and compatible cache scope.

The response's `model`, `provider`, `usage` and `latency_ms` describe the successful adapter. `request_latency_ms` includes retries and waiting. `known_cost_usd` sums all reconciled attempt costs as a Decimal string. If `accounting_complete` is false, the sum excludes unknown charges. A zero known subtotal can coexist with outstanding holds. Cache hits have zero attempts and no new spend.

Inspect `gateway.executor.metrics.recent` for up to 100 internal execution snapshots. Each records the original model, skips, actual attempts, health state at admission, latency, retry and fallback decisions. Each attempt links the estimates, settled counts and costs in its reservation. `unresolved_cost` sums **estimated holds** at execution time. Later accounting corrections live in the governance ledger. No prompt text or raw provider exception is included in these records.

## API examples

Start a single worker using the [README](../../README.md). A healthy, fresh process returns one attempt and no fallback.

```sh
curl -s -H "X-API-Key: $GATEWAY_ENGINEERING_KEY" http://127.0.0.1:8000/api/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"mock-medium","messages":[{"role":"user","content":"Hello world"}]}'
```

For a deterministic failure demonstration run this in a fresh Python process from the project root. Scripts are local test inputs and cannot be supplied through HTTP.

```python
import asyncio
import httpx
import os
from app.main import app, gateways

gateway = gateways["engineering"]
from app.providers.base import ErrorCode, ProviderError

async def demo():
    adapter = gateway.providers.get("mock-local")
    adapter.script.extend(ProviderError(ErrorCode.PROVIDER_UNAVAILABLE) for _ in range(2))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        response = await c.post("/api/v1/chat/completions", headers={"X-API-Key": os.environ["GATEWAY_ENGINEERING_KEY"]}, json={
            "model": "auto", "messages": [{"role": "user", "content": "Hello world"}]
        })
        print(response.json())
        print(gateway.governance.balances())

asyncio.run(demo())
```

Expect three attempts, `fallback_used=true`, `mock-medium` and incomplete accounting because the two failures supplied no usage. Run `python -m pytest tests/test_resilience.py -q` for scripted recovery, cancellation and deadline cases.

## Worked recovery example

With a two-failure threshold, ten-second cooldown and fixed half-cap jitter, the local breaker opened at 0.05 s. An immediate request skipped local inference. A failed probe at 10.05 s reopened the circuit. A successful probe at 20.05 s closed it. The successful local mock still omitted usage. Provider health and billing completeness are independent.

## Production considerations

Retries amplify traffic during outages. Four gateway attempts multiplied by three hidden SDK attempts could produce twelve provider calls. Disable nested retries, enforce shared retry budgets and isolate slow providers with separate concurrency bulkheads and bounded queues. Monitor queue delay and fallback saturation to detect cascading failures.

A distributed breaker could coordinate cooldowns, probe leases and generation numbers through atomic Redis operations. Expiring leases and fencing guard against stale completions. Consider per-region isolation and coordination failure modes before sharing state. The demo implements none of that infrastructure.

An internal attempt ID does not make external generation idempotent. Use documented upstream idempotency features where available and reconcile ambiguous charges. A future streaming gateway should avoid transparent replay once any output has reached the client. A second generation may duplicate or contradict the first.

## Interview questions

1. **Why limit attempts globally and per provider?** A global ceiling bounds amplification. The provider ceiling preserves capacity to try an independent failure domain.
2. **Why separate throttling from health?** A provider can be healthy while enforcing an account limit. Respect its retry window without opening a broad outage circuit.
3. **Why reserve again on fallback?** A previous attempt may already have consumed resources, and the next model may have different prices and limits.
4. **Why use half-open probes?** Bounded trials test recovery without immediately sending the entire backlog. Epochs reject stale health updates.
5. **Why avoid replay after an ambiguous timeout?** The upstream may have completed work or a side effect. Replaying can duplicate charges or actions even when the caller saw no response.
