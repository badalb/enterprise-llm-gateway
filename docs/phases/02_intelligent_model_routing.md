# Phase 2 — Intelligent model routing

A model that labels sentiment well may produce poor code. Sending every request to the most capable model wastes money on simple work. Routing lets callers describe the task and constraints without choosing a provider.

## Strategy and workflow

Explicit selection checks one candidate. Automatic selection checks the entire catalog. A weighted sum could let a low price compensate for missing capabilities. Filtering first makes each policy limit mandatory.

```mermaid
flowchart TD
    A[Validate chat request] --> B[Explicit task or keyword classification]
    B --> C[Merge policy and caller constraints]
    C --> D[One named model or full catalog]
    D --> E[Estimate cost for each candidate]
    E --> F[Filter and record all rejection reasons]
    F -->|Empty| G[Reject before provider lookup]
    F -->|Eligible| H[Sort by cost, quality, P95 and ID]
    H --> I[Record decision and execute selected adapter]
```

The last user message drives classification. A validated explicit `task` takes precedence. Multiple competing keyword rules use `complex_reasoning` conservatively. Unrecognized statements use the general quality floor of 0.80. English keywords miss paraphrases, negation and conversation history. A caller can mislabel a task, so this classifier is unsuitable for security enforcement.

## Fictional benchmarks and policy

[models.json](../../configs/models.json) supplies per-task quality scores from 0 to 1, P95 milliseconds, capabilities, context, output limits and USD rates per million tokens. All figures are fictional. In production, measure quality on held-out examples per workload and segment latency by input length, region and load.

[routing_policy.json](../../configs/routing_policy.json) requires every category. Restart after edits.

| Task | Minimum quality | Maximum P95 ms | Maximum estimated USD |
| --- | ---: | ---: | ---: |
| classification | 0.85 | 300 | 0.001 |
| summarization | 0.80 | 900 | 0.02 |
| question_answering | 0.80 | 500 | 0.01 |
| code_generation | 0.85 | 1000 | 0.03 |
| complex_reasoning | 0.90 | 1200 | 0.20 |
| general | 0.80 | 1000 | 0.20 |

Every task requires chat. The router adds caller-required capabilities and temperature when supplied. Requests can raise `min_quality` or lower `max_p95_ms` and `max_cost_usd`. Missing quality or latency disqualifies a candidate. Disabled models, insufficient context and excessive output reservations also fail. Tool calling is a capability check only. The mocks never execute tools.

## Estimated cost and explainability

Decimal arithmetic computes `(input words × input rate + max_output_tokens × output rate) / 1,000,000`. For two input words and 128 reserved output tokens, small costs an estimated USD 0.0000386. A ceiling below that rejects all three. A ceiling can remove expensive alternatives or prevent execution entirely. It cannot make a more expensive model win under lowest-cost ranking.

Equal costs favor higher workload quality, lower P95 and finally ascending model ID. With `gateway = app.main.gateways["engineering"]`, inspect `gateway.router.route(request, gateway.models)` for the version, task, selected model and provider, estimated cost, quality, P95, ranked eligible IDs, exclusions and selection reason. Failures retain rejection reasons internally. The public response keeps the Phase 1 contract.

## API examples

Start the server using the [README](../../README.md). Run these examples in a shell.

```sh
chat() {
  curl -s -H "X-API-Key: $GATEWAY_ENGINEERING_KEY" http://127.0.0.1:8000/api/v1/chat/completions \
    -H 'Content-Type: application/json' -d "$1"
  echo
}
chat '{"model":"auto","messages":[{"role":"user","content":"Classify this"}]}'
chat '{"model":"auto","messages":[{"role":"user","content":"Write a Python function"}]}'
chat '{"model":"auto","messages":[{"role":"user","content":"Prove this theorem"}]}'
chat '{"model":"auto","required_capabilities":["tool_calling"],"messages":[{"role":"user","content":"Hello world"}]}'
chat '{"model":"mock-medium","task":"general","messages":[{"role":"user","content":"Hello world"}]}'
chat '{"model":"auto","max_cost_usd":"0","messages":[{"role":"user","content":"Hello world"}]}'
```

The first five select small, medium, large, medium and medium. The last returns HTTP 422 with `NO_ELIGIBLE_MODEL`. Explicit requests retain HTTP 404 for unknown or disabled IDs and HTTP 400 for unsupported capabilities or token limits. Policy failures return 422. No failed route calls a provider.

## Interview questions

1. **Why filter before ranking?** A cheap model that cannot fit a prompt cannot execute it safely. Ranking only feasible candidates keeps constraints binding.
2. **Why reserve maximum output?** Actual output length is unknown before execution. This gives a conservative estimate under the mock token convention.
3. **Why use workload scores?** Classification accuracy provides little evidence of code correctness. Benchmark against the task being served.
4. **Why reject missing P95?** Absence of evidence cannot establish compliance with a latency requirement. Record the gap for operators.
5. **How would you reproduce a decision?** Retain policy and catalog snapshots, classifier version, effective constraints and candidate scores. The deterministic sort resolves ties consistently.

## Production limitations

Word counts omit tokenizer and message overhead. P95 is a static estimate, never a deadline guarantee. Actual adapter latency remains separately measured. Provider usage is simulated or unknown, and no billed cost is available. This per-request filter does not reserve funds or track tenant spending. Separate components handle caching, fallback, circuit breaking and tenant authentication.
