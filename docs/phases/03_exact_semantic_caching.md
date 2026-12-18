# Phase 3 — Exact and semantic response caching

Repeated public questions can reuse a complete answer. Exact lookup matches the normalized request. Semantic lookup can also reuse an answer to a paraphrase. A gateway response hit skips inference entirely. Provider-side prompt caching reuses computation for a prompt prefix inside the provider and still requires a provider request and generation.

## Execution workflow

```mermaid
flowchart TD
    A[Validate and route] --> B{Eligible public FAQ?}
    B -->|No| P[Call provider]
    B -->|Yes| E{Exact match?}
    E -->|Yes| H[Return cached text with fresh request ID]
    E -->|No| S[Filter compatible entries and compare vectors]
    S -->|Above or at threshold| H
    S -->|Miss| P
    P --> V{Valid complete answer to eligible request?}
    V -->|Yes| W[Store text with fixed expiry]
    V -->|No| N[Return result or safe error without storing]
    W --> R[Return generated answer]
```

Routing runs first, even for a warm cache. A caller cannot retrieve a response for a model rejected by current policy.

## Keys and isolation

SHA-256 covers sorted, compact JSON of the validated request and server scope. The gateway resolves model, provider and task first. The key includes ordered messages and roles, system instructions, generation settings, required capabilities, routing limits, tenant, authorization scope, model configuration version, prompt version, response schema and context version. Only the bypass switch is omitted. Semantic partitions additionally omit the final user text.

Phase 6 binds the HTTP API to authenticated tenant scopes. Clients cannot set tenant or authorization fields. Tests use internal scopes to simulate separation. A missing scope component blocks reuse. Never send private data to the demo. Hashes are identifiers and provide no encryption.

## Eligibility and similarity

[Cache policy](../../configs/cache_policy.json) enables both paths for question answering and general requests. A closed list of single-turn public FAQ forms and topics limits both paths. Other inputs bypass caching, including multi-turn or system prompts, personalized or current-data questions, capability requests, nonzero temperature, and explicit bypass. Trusted sensitivity, side-effect and freshness flags also disable reads and writes. A bypass leaves existing entries untouched.

The mock embedding uses concept indicators with aliases such as ML and machine learning, plus a small phrasing feature. Search first requires an identical partition, intent and topic. Definitions, benefits and risks have distinct intents. Among compatible entries, choose the largest cosine score at or above 0.95. Cosine is the dot product divided by the two vector lengths. A zero vector scores zero. Raising the threshold to 0.99 rejects the example paraphrase, which scores about 0.981.

These rules and vectors cannot establish production semantic equivalence. The mock echoes the original prompt, so a semantic hit visibly returns the earlier wording. Evaluate false hits on negation, numbers, time references and authorization changes before expanding coverage.

## Run the API example

Start Uvicorn from the [README](../../README.md) with an empty cache. Run in order.

```sh
for question in 'What is machine learning?' 'What is machine learning?' 'Can you explain ML?' 'What are the risks of ML?' 'What is gravity?' 'What is the weather today?'; do
  curl -s -H "X-API-Key: $GATEWAY_ENGINEERING_KEY" http://127.0.0.1:8000/api/v1/chat/completions \
    -H 'Content-Type: application/json' \
    -d "{\"model\":\"auto\",\"messages\":[{\"role\":\"user\",\"content\":\"$question\"}]}"
  echo
done
curl -s -H "X-API-Key: $GATEWAY_ENGINEERING_KEY" http://127.0.0.1:8000/api/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"auto","cache_bypass":true,"messages":[{"role":"user","content":"What is machine learning?"}]}'
```

Expected statuses in order are MISS, EXACT_HIT, SEMANTIC_HIT, MISS, MISS, BYPASS and BYPASS. Only the two hits avoid provider calls. Each response has a fresh request ID. Hits report usage source `cache` and zero newly consumed provider tokens. Unknown provider usage on a miss remains unknown.

## Storage and invalidation

One lock protects a shared 128-entry LRU, lazy expiry and counters. Both hit paths refresh recency. A hit never extends the 300-second TTL. The injected monotonic clock makes expiration deterministic in tests. Bump the server-side version when model settings, prompt templates, schema or knowledge change. Old partitions become unreachable and expire naturally. Restarting clears storage. Only nonempty validated completions with finish reason `stop` are stored.

Provider calls run outside the lock. Concurrent cold misses can cause a stampede. A future single-flight implementation could share one in-progress result per scoped exact key, release waiters on failure and avoid storing errors. The current lock protects state without coalescing calls.

## Metrics and economics

Inspect `app.main.gateways["engineering"].cache.metrics` in the running process. Counters start at zero per process.

- Total requests count successful routes reaching cache policy, including bypasses and later provider failures. Validation and routing failures are excluded.
- Eligible requests equal exact hits plus semantic hits plus misses. A miss counts even when the subsequent provider call fails.
- Combined hit rate equals both hit counts divided by eligible requests, or zero when empty. Provider invocations avoided equal both hit counts combined.
- Estimated gross USD savings sum the current routing cost estimate on hits. This uses maximum output tokens and fictional prices. It excludes lookup overhead and does not measure actual bills.
- Mean lookup time divides cumulative lookup milliseconds by eligible requests. It includes policy, keying and search. Bypasses report zero lookup time. Request latency spans gateway service entry through response construction and storage, excluding HTTP transport. The existing latency field measures only adapter execution.
- Expirations count removed stale entries. Evictions count live entries displaced by capacity.

## Production limitations

In-memory scans are linear and process-local. Redis could store scoped exact values with atomic TTL and memory limits. A vector database could replace the scan with filtered nearest-neighbor retrieval. Enforce authorization before retrieving candidates, verify expiry and versions against authoritative records, and coordinate deletion across both stores. Poisoning remains possible if a valid-looking answer is incorrect or malicious. Restrict writers, validate outputs, audit reuse and support targeted purges.

## Interview questions

1. **Why route first?** Model eligibility can change. Resolving it before lookup prevents reuse under a disallowed model.
2. **Why check intent separately?** Two questions about risks and benefits share vocabulary yet require different answers.
3. **How do you measure harmful hits?** Sample hits, independently label answer suitability, and track false reuse by task and threshold alongside hit rate.
4. **Why combine TTL with LRU?** TTL bounds age while LRU limits memory and favors recently reused entries.
5. **How should savings be validated?** Compare provider calls, billed tokens and end-to-end latency against a controlled uncached sample, accounting for embedding and storage overhead.
