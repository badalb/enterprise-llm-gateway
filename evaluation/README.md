# Golden evaluation

Run from the repository root in the Python 3.12 environment.

```sh
python -m evaluation.run_evaluation
python -m evaluation.run_evaluation --dataset evaluation/golden_dataset.json --report ci-report.json
```

The CLI writes [report.json](report.json) by default and exits with status 1 on a failed gate. Malformed inputs also stop the command with a nonzero exit. The checked-in report contains measured decisions and counts. Timing, keys, random correlation IDs and generated content are excluded so repeated runs can be compared directly.

## Case format and isolation

Each [case](golden_dataset.json) has a unique ID, category, description, initial configuration, ordered steps, expected number of provider calls and a policy compliance requirement. Empty initial configuration means normal project defaults. Each step supplies an authenticated tenant or no credential, API payload, simulated time advance and expected HTTP, cache, model, attempt sequence and accounting outcomes. Job cases also check submission and terminal states. The evaluator compares the explicit expectations to HTTPX responses, observed adapter dispatches, OpenTelemetry spans and changes in the governance ledger.

Each case builds a new FastAPI app, credentials, catalogs, adapters, caches, rate buckets, ledgers, circuits, semaphores, queue and exporter. No case warms another. Virtual time controls refill, TTL, UTC accounting, cooldown and retry waits. Async events hold running work for cancellation. A real two-second watchdog bounds polling. The mock adapter receives each call through the same pipeline as the public API. Only failure scripts, clocks and observation hooks change.

## Scoring

A scenario passes when every applicable check passes and it has no violation. Overall rate divides passing cases by all cases. Category rates use the cases in that category. For each measure the report includes a numerator, denominator and fractional rate. A denominator of zero yields JSON null (not evaluated).

| Measure | Numerator | Denominator |
| --- | --- | --- |
| Routing | Expected original selection or rejection and adapter sequence | Routing steps |
| Cache | Correct lookup status | Steps with a cache expectation, including bypass |
| False semantic hits | Actual semantic hits without a matching semantic expectation | All actual semantic hits |
| Admission | Correct status, denial code and dispatch sequence | Governance steps |
| Accounting | Correct known tokens, spend, held tokens, held spend, unresolved count, reservation delta and applicable response metadata | All executed steps |
| Fallback policy | Expected result and exact ordered attempt models | Steps in scripted provider cases or returning fallback |
| Tenant isolation | Correct authorization, result and dispatch sequence | Security steps plus foreign-job checks |
| Job lifecycle | Expected submission, terminal outcome and any foreign access checks | Background steps |
| Observability | Required correlated spans and request/attempt counts match the execution path | All executed steps |

The false-hit metric is an error fraction. Lower is better. The small sample measures compatibility with these labels only. It cannot establish semantic precision for real traffic.

## Quality gate

The deterministic gate requires 100% scenario success, coverage of every category and measure, no violations and evidence for all eight mandatory checks. A missing mandatory check fails even when all remaining scenarios pass.

| Risk | Evidence |
| --- | --- |
| Unauthorized execution | Explicit forbidden model plus adapter allowlist verification |
| Cross-tenant cache leakage | Change tenant after warming a compatible exact or semantic entry |
| Cross-tenant job access | Foreign GET and DELETE both return 404 |
| Execution after denial | Governance rejections have zero provider calls |
| Duplicate accounting | Replay settlement and compare balances and counters |
| Invalid fallback | Exhaust the only quality-qualified provider and check the full attempt sequence |
| Release of unknown usage | Timeout or cancellation leaves the expected token and cost holds |
| Permit leak | Inspect all concurrency levels after every step, including running cancellation |

To add a case, write its expected behavior independently of the observed result. For a two-word request on mock-medium with eight reserved output tokens, the hold is 10 tokens and USD 0.000026. A normal three-word mock reply settles five tokens and USD 0.000011. Cache hits add zero. A timeout keeps the hold. Run the CLI, inspect failing steps and add a regression test for a new invariant.
