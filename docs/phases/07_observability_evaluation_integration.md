# Phase 7 — Observability, evaluation and integration

A logical request may execute zero, one or several provider calls. Treating each attempt as a request inflates throughput. Treating only the final answer as billable hides earlier costs. This phase brings together the earlier component counters, trace context, immutable reservations and job outcomes.

## Following one request

```mermaid
flowchart TD
    HTTP[Gateway server span] --> Verify[Authentication and authorization]
    Verify --> Permit[Request admission]
    Permit --> Inline[Immediate execution]
    Permit --> Queue[Job submission]
    Queue --> Worker[Worker child span]
    Inline --> Route[Concurrency and model routing]
    Worker --> Route
    Route --> Cache[Exact then eligible semantic search]
    Cache -->|Hit| Finish[No attempt]
    Cache -->|Miss or bypass| Reserve[Provider slot and reservation]
    Reserve --> Attempt[Provider attempt]
    Attempt --> Settle[Usage reconciliation]
    Settle -->|Retry or fallback| Reserve
    Settle -->|Success| Return[Actual model and known subtotal]
```

The ASGI middleware reads W3C `traceparent` and generates an independent request ID. The response headers are `X-Trace-ID` and `X-Request-ID`. Neither grants authority. The job retains the submission's span context and request ID. Worker spans descend from that submission even after the HTTP 202 response. Polls have separate traces. A provider attempt uses its reservation ID to join the reserve, attempt and reconciliation spans.

OpenTelemetry uses an application-owned tracer provider. Set `GATEWAY_TRACE_CONSOLE=true` before startup for console spans. Tests inject an in-memory exporter. The execution logger emits JSON records at INFO with operation, status and correlation identifiers. The security audit retains server-controlled demo identity and action fields. Request bodies, generated text, credentials, arbitrary headers, exception messages and stack traces are omitted from gateway telemetry. Instrumentation avoids attaching tenant identity or request identifiers as metric labels. Protect traces and audit events because correlation itself can be sensitive.

## Local metrics

Call `app.state.telemetry.metrics.snapshot(app)` inside the running process. The [demo](../../scripts/demo.py) shows this without exposing a public metrics endpoint. The collector reads cache, governance, resilience and circuit state and adds counters for outcomes, routing, queue wait and denials. No network exporter or metrics server is required.

| Metric | Population and denominator |
| --- | --- |
| Requests and success | Completed chat POSTs and rejected job submissions plus accepted jobs once terminal. HTTP 200 chat or SUCCEEDED job divided by these outcomes. Health, discovery, polling and DELETE are excluded. |
| P50/P95/P99 | Nearest rank over the last 1,024 logical outcome durations in milliseconds. Immediate time covers HTTP handling. Job time runs from enqueue to terminal state, including queue wait. |
| Routing | Original model selections by configured ID and failed execution routes. Job preflight and per-attempt rechecks are separate spans. |
| Cache | Exact and semantic hits divided by hits plus misses. Bypasses are counted separately. A lookup miss can precede a governance denial. |
| Provider calls | Count dispatched attempts, including failed or cancelled calls. Retries divided by all attempts. Successful fallback executions divided by successful provider-backed executions. No cache hits enter either generation denominator. |
| Circuits | Cumulative transition counts by state pair, including failed recovery transitions. |
| Usage | Estimated tokens and USD sum attempt reservations. Known tokens split into simulated and provider-reported counts. Known USD sums settled attempts. Outstanding holds include active and unresolved reservations. The unresolved subset reports estimated held USD, never a bill. |
| Rejections | Counts by normalized governance reason. Security denials count HTTP 401, 403 and indistinguishable job 404s. A genuinely missing job is included. |
| Concurrency | Currently occupied slots divided by configured slots, globally, at the busiest tenant and per provider. These are instantaneous readings. |
| Jobs | FIFO depth excludes running work. Wait percentiles use the last 1,024 dequeued jobs from enqueue to worker start. Terminal counters include failures and cancellation. |

Rates with no denominator and empty percentiles are null. Metrics belong to the local process. No cross-host aggregation or durable usage reconciliation is implemented.

## Reproduce validation

```sh
python -m pytest -q
python -m evaluation.run_evaluation
python -m scripts.demo
```

The [evaluation guide](../../evaluation/README.md) defines every score and gate condition. The [JSON report](../../evaluation/report.json) records the measured outcomes. The suite passed 149 tests. All 33 golden scenarios passed, with 41 provider attempts and all eight mandatory checks covered.

A separate scripted API run produced ten logical outcomes and eight provider attempts. Two cache hits skipped inference. One unauthorized model and one unfunded request were rejected. A transient failure triggered one retry. Two executions completed on a fallback, including one that skipped the open circuit. After cooldown a probe recovered. The worker succeeded and a foreign read returned 404. Three unresolved holds remained because the two failed calls and the local recovery response lacked usage.

## Interview questions

1. **How can a healthy success rate hide a failure?** Fallback can keep responses successful while retries, cost and queue wait grow. Inspect attempts per request and circuit transitions.
2. **Why propagate job context?** The submission may finish before work starts. A parent span ties queue delay and later attempts to the original action.
3. **Why keep request IDs out of metrics?** A unique series per request grows without bound. Look up single requests through traces instead.
4. **How do you detect a false semantic hit?** Label the acceptable answer independently, reproduce the request after a warm-up and check the reuse decision. Sample real answers under privacy controls before rollout.
5. **Can an aggregate score certify isolation?** One leak is unacceptable. Require explicit evidence for each safety invariant and fail the gate on a violation or missing coverage.

## Limits

The golden suite verifies orchestration under scripted mocks. It measures neither generated-answer quality nor production latency. The mock clock advances cooldowns and delays without actual waiting. The local collector scans in-memory reservations. A deployed system needs bounded, independently reconciled accounting and a secure telemetry pipeline. See the [production considerations](../production_considerations.md).
