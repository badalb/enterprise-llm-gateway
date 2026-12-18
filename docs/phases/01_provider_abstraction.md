# Phase 1 — Unified LLM provider abstraction

## Why isolate providers?

An application asking for a completion should not need to parse vendor-specific choice arrays, content blocks or stop codes. A stable contract keeps those differences inside each adapter. Model capabilities still vary, so the gateway checks them before dispatch.

## Design and execution

**Adapter.** Each implementation converts a validated conversation to a fictional provider payload and maps its synthetic reply into a typed completion. OpenAI-style choices, Anthropic-style content blocks and a local flat response all yield `text`, `finish_reason` and `usage`.

**Strategy.** The asynchronous `LLMProvider` protocol makes implementations interchangeable. The model registry reads `configs/models.json` at startup and supplies limits, capabilities, illustrative USD prices per million tokens and the provider identifier. The provider registry maps that identifier to an object. Explicit lookup selects exactly one strategy. Both registries reject duplicate identifiers.

```mermaid
sequenceDiagram
    participant C as Client
    participant A as FastAPI
    participant G as GatewayService
    participant M as ModelRegistry
    participant P as ProviderRegistry
    participant D as Mock adapter
    C->>A: POST /api/v1/chat/completions
    A->>G: Validated GatewayRequest
    G->>M: Resolve enabled model
    M-->>G: Limits, capabilities, provider ID
    G->>G: Check parameters and context
    G->>P: Lookup provider ID
    P-->>G: LLMProvider
    G->>D: Await complete
    D->>D: Translate payload and simulate reply
    alt Success
        D-->>G: Completion
        G-->>A: Add IDs and elapsed time
        A-->>C: 200 GatewayResponse
    else Provider failure
        D-->>G: Exception
        G-->>A: Normalized error
        A-->>C: Safe error code
    end
```

## Try the custom API

This API is not fully OpenAI-compatible. Start Uvicorn as described in the [README](../../README.md), then run the following commands.

```sh
base=http://127.0.0.1:8000/api/v1
curl -s -H "X-API-Key: $GATEWAY_ENGINEERING_KEY" "$base/models"
for model in mock-small mock-medium mock-large; do
  curl -s -H "X-API-Key: $GATEWAY_ENGINEERING_KEY" "$base/chat/completions" -H 'Content-Type: application/json' \
    -d "{\"model\":\"$model\",\"messages\":[{\"role\":\"user\",\"content\":\"Hello world\"}]}"
  echo
done
```

| Model | Provider | Expected text | Usage source |
| --- | --- | --- | --- |
| mock-small | mock-local | Local: Hello world | unknown |
| mock-medium | mock-openai | OpenAI: Hello world | simulated |
| mock-large | mock-anthropic | Anthropic: Hello world | simulated |

Each response also includes a generated UUID in `request_id`, the selected model and provider, `finish_reason` and `latency_ms`. The gateway measures elapsed adapter time with a monotonic clock. There is no synthetic delay. These times measure local Python work and cannot predict real inference latency.

Send one or more system, user or assistant messages. Optional `temperature` ranges from 0 to 2 on medium and large. It is forwarded but does not change deterministic output. `max_output_tokens` defaults to 128. The gateway checks the requested output against the model limit and the combined input and output against the context window. Mocks count whitespace-separated words across all messages and echo only the final message with a label. Truncation yields `length`, otherwise `stop`. Local usage has null input and output counts.

## Errors

Failures return a stable envelope such as `{"error":{"code":"INVALID_REQUEST"}}`. Validation inputs and provider exception text stay out of responses.

| HTTP | Code | Meaning |
| --- | --- | --- |
| 400 | INVALID_REQUEST | Malformed input, auto selection in Phase 1 only, unsupported option or exceeded limit |
| 404 | MODEL_NOT_FOUND | Unknown or disabled model |
| 429 | RATE_LIMITED | Upstream throttling |
| 502 | AUTHENTICATION_ERROR | Upstream authentication failure |
| 503 | PROVIDER_UNAVAILABLE | Missing adapter or unexpected adapter failure |
| 504 | TIMEOUT | Upstream timeout |

Adapters can raise typed errors. The service preserves those codes and translates timeouts and unexpected exceptions. Tests inject failures without adding public fault switches.

## Interview questions

1. **Why separate Adapter and Strategy?** Adapter translates formats. Strategy lets the service invoke any registered implementation through the same method.
2. **Why two registries?** Multiple models can share one adapter while retaining independent limits, pricing and lifecycle settings.
3. **Why keep missing counts null?** Zero claims a measurement. Unknown usage requires separate reconciliation before billing.
4. **Why return 502 for upstream authentication failure?** A provider credential failure belongs to the gateway integration. Asking the caller to authenticate again would misdiagnose it.
5. **What does adapter latency omit?** Request parsing, catalog checks, response serialization and client transport. End-to-end monitoring needs a separate measurement.

## Production limitations

Run on loopback only. Phases 2–6 add routing, caching, governance, resilience and authenticated tenant isolation. Prices are illustrative. Real adapters need model-specific tokenizers, secure credential handling, explicit timeouts and vendor error mapping. Catalog changes require restart. Validate the catalog against deployed adapters before rollout.
