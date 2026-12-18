# Phase 4 — Token rate limiting, quotas and budgets

Two requests can consume vastly different compute. A request bucket protects gateway capacity, a weighted generation bucket controls bursts of inference work, and calendar-day limits govern sustained usage. A financial budget also captures differences in input, output and model pricing.

## Policy and clocks

[governance_policy.json](../../configs/governance_policy.json) supplies the defaults. Phase 6 applies these ceilings to independent tenant scopes. The API accepts no tenant or accounting identifiers.

| Control | Default | Debit |
| --- | --- | --- |
| Request bucket | 120 permits, refill 10/s | One per validated chat request, even on cache hits and routing failures |
| Generation bucket | 65,536 permits, refill 4,096/s | Estimated input words plus maximum output tokens on admitted misses and bypasses |
| Daily quota | 1,000,000 tokens | Reserve generation weight, settle known usage |
| Daily budget | USD 5.00, warning at 80% | Reserve estimated cost, settle known cost |

Buckets start full. Each acquisition adds elapsed monotonic seconds times refill rate, capped at capacity. A rejected acquisition consumes no permits. The retry estimate rounds the deficit divided by refill rate up to whole seconds. Generation permits are never refunded, even for a short response or failed adapter lookup. They pace admitted work. Quota and budget holds are independent and can be released.

A separate UTC clock determines the calendar date at admission. Each reservation keeps that date and the original pricing. A settlement after midnight updates the original window. The next day starts with independent balances. Tests inject both clocks.

## Execution workflow

```mermaid
flowchart TD
    A[Validate request] --> B{Request permit?}
    B -->|No| X[Reject before provider]
    B -->|Yes| C[Route under existing policy]
    C --> D{Cache hit?}
    D -->|Yes| H[Record avoided generation and return]
    D -->|No| E{Quota, budget and weighted permits available?}
    E -->|No| X
    E -->|Yes| F[Reserve and snapshot prices]
    F --> G{Adapter available?}
    G -->|No| L[Release daily holds and return error]
    G -->|Yes| I[Await adapter outside lock]
    I --> J{Complete usage known?}
    J -->|Yes| K[Settle actual usage in original window]
    J -->|No| U[Keep unresolved holds]
    K --> V[Cache eligible success and return result or error]
    U --> V
```

## Atomic admission and settlement

One process lock serializes daily balance checks, generation permit acquisition, reservation creation and later transitions. The weighted debit is the last admission check. A failed daily check leaves generation permits untouched, and a failed debit leaves both daily balances untouched. The earlier request permit remains spent. No lock spans provider I/O. The gateway never downgrades a model to fit a budget.

For each resource, available capacity is the nonnegative remainder after subtracting known consumption and outstanding holds. Utilization measures known consumption divided by total capacity. The budget warning includes holds to signal pressure before settlement. Overages can raise utilization above 100%.

| State | Meaning |
| --- | --- |
| RESERVED | Generation admitted with a unique ID and outstanding holds |
| RECONCILED | Complete input and output counts priced using the saved rates |
| RELEASED | Confirmed failure before invocation, daily holds returned |
| UNRESOLVED | Consumption uncertain, full daily holds retained pending evidence |

Duplicate identical settlements are harmless. Conflicting reports and invalid transitions raise an error. A late complete report can settle an unresolved record. A timeout, cancellation, partial token report or unknown local usage leaves the reservation outstanding. A response with known usage can incur cost even if its text is unusable.

**Estimates cannot guarantee an absolute spending ceiling.** Actual usage may exceed the hold. The ledger records the full amount and future requests must fit the remaining capacity. In production, persist the reservation ID, provider request ID, pricing version and timestamps. Match delayed metering or invoice records against these identifiers, deduplicate events, apply audited adjustments to the original window and investigate unmatched records. Never infer zero spend from elapsed time.

## API examples

Start a single worker using the [README](../../README.md). This example uses two simulated input tokens and reserves up to eight output tokens.

```sh
curl -i -H "X-API-Key: $GATEWAY_ENGINEERING_KEY" http://127.0.0.1:8000/api/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"mock-medium","messages":[{"role":"user","content":"Hello world"}],"max_output_tokens":8}'
```

For a controlled example set `daily_budget_usd` to `"0.000030"` in a local policy copy used by a test instance. The first call reserves USD 0.000026 (86.67% committed). The mock returns two input and three output tokens, consuming USD 0.000011 (36.67% utilized). The remaining USD 0.000019 cannot cover another reservation. A second call returns HTTP 429 with `{"error":{"code":"BUDGET_EXCEEDED"}}`. Run `python -m pytest tests/test_governance.py -q` to reproduce without changing the development policy.

The following request exercises the unknown-usage path. The local adapter returns a successful answer while the hold remains unresolved.

```sh
curl -i -H "X-API-Key: $GATEWAY_ENGINEERING_KEY" http://127.0.0.1:8000/api/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"mock-small","messages":[{"role":"user","content":"Hello world"}]}'
```

| HTTP | Error | Retry-After |
| --- | --- | --- |
| 429 | REQUEST_RATE_LIMITED | Seconds until one request permit |
| 429 | TOKEN_RATE_LIMITED | Seconds until the requested weight |
| 422 | REQUEST_EXCEEDS_TOKEN_CAPACITY | Omitted, reduce the request |
| 429 | TOKEN_QUOTA_EXCEEDED | Seconds to UTC midnight if a fresh day can fit it |
| 429 | BUDGET_EXCEEDED | Same daily rule |

Retry estimates assume no competing admissions. A hold may settle sooner. No automatic retry occurs.

## Metrics

Set `gateway = app.main.gateways["engineering"]` and inspect `gateway.governance.metrics` for tenant counters. Admitted includes cache hits and successful generation admissions, even if an adapter later fails. Rejections count governance denials by bounded error code. Validation and routing failures are excluded. Estimated totals count all generation reservations. Actual totals include only reconciled usage. Cache savings use avoided maximum generation weight and estimated gross cost. Mock prices and token counts do not represent invoices.

`gateway.governance.balances()` returns daily quota and budget snapshots with reserved, consumed, available, utilization and budget warning values. Pass a UTC date to inspect a previous day. Unresolved counts are outstanding records. Overage counters sum positive differences per reservation. Keep request and reservation IDs in the ledger, outside metric labels.

## Production architecture and limitations

The demo retains all records in memory, loses state on restart and gives each worker independent limits. It has no durable audit history. Background workers inside one process share limits.

A shared Redis deployment could use a Lua script to read server time, refill buckets, validate every condition and commit all admission updates in one atomic execution. Validate before writing since script errors do not roll back earlier writes. Use integer micro-units with suitable precision for money. Redis Cluster requires the script's keys in one hash slot. Use a trusted common hash tag such as `{scope42}:tokens`, `{scope42}:quota:2026-01-01` and `{scope42}:reservation:id`. A shared global limit across slots needs separate coordination. Avoid expiring unresolved holds at midnight.

Use a durable transactional ledger with unique settlement keys for financial accounting. Coordinate dispatch and ledger writes through recoverable states and a durable event log. Reconcile Redis counters against the ledger and provider statements after failures. Retain historical data according to an explicit retention policy.

## Interview questions

1. **Why charge cache hits a request permit?** Routing, validation and lookup still consume gateway capacity. Hits avoid generation permits and daily spend.
2. **How do concurrent requests avoid double reservation?** Serialize the balance checks and debits together. Release the lock before waiting on inference.
3. **Why keep holds after timeouts?** The upstream may finish and bill after the client stops waiting. Resolve the uncertainty with provider evidence.
4. **Why snapshot window and rates?** Late reports belong to the original accounting date and price schedule. Current prices can distort historical spend.
5. **Why can a budget be exceeded?** Input estimation and provider metering can disagree. Record the overage, restrict new work and calibrate future reservations.
