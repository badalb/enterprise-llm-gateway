# Phase 0 — Project scaffolding

## What and why

A runnable FastAPI process, validated configuration, chat schemas and local tests establish a baseline before routing or inference introduces variable cost and latency.

## Decisions

- Load settings once when constructing the application. Unsupported execution modes fail startup, making accidental live configuration visible.
- Keep health independent of external dependencies. It measures process responsiveness.
- Define the public message format first. Defer adapter interfaces until Phase 1 provides a concrete mock implementation.

## Execution

After [setup](../../README.md), run `python -m pytest -q`. The tests exercise HTTP health, chat route absence, default settings and invalid mode rejection.

Try the contract locally without a server. This example includes the model required since Phase 1.

```python
from app.models.chat import GatewayRequest

request = GatewayRequest(model="mock-small", messages=[{"role": "user", "content": "Hello"}])
print(request.model_dump_json())
```

## Interview questions

1. What failures can a healthy process still experience during inference?
2. How would you add a vendor-specific capability while preserving the public schema?
