# Learning summary

Trace one prompt through the project, then change one constraint at a time.

| Phase | Engineering question | Experiment |
| --- | --- | --- |
| 0 | Where should configuration fail? | Try an invalid execution mode and inspect the startup validation. |
| 1 | Which metadata survives provider normalization? | Compare local unknown usage with simulated medium usage. |
| 2 | Why filter before ranking? | Compare classification with complex reasoning under the same price ceiling. |
| 3 | When is an answer safe to reuse? | Repeat a definition, paraphrase it, then ask about risks and switch tenant. |
| 4 | What can be counted before generation? | Compare a maximum-output hold with the settled shorter reply. |
| 5 | How does recovery change spend? | Inspect every reservation after a failed attempt and a successful fallback. |
| 6 | Which permissions survive queueing? | Revoke a queued job's grant and inspect the ledger for absence of dispatch. |
| 7 | What would prove the system behaved correctly? | Join attempt spans to reservation IDs, then remove a mandatory test case and observe the failing gate. |

## Three distinctions to defend in a design review

1. **A request and a provider call have different lifecycles.** A cache hit has no calls. An apparently successful fallback can leave several bills unresolved.
2. **A prediction and a measurement answer different questions.** Estimated P95 and maximum-output spend inform admission. Observed duration and settled usage support retrospective analysis. The mock benchmarks cannot predict provider performance.
3. **A successful response is only part of correctness.** Policy compliance, authorization, accounting and cleanup remain mandatory when the answer succeeds, fails or never reaches the caller.

Run `python -m scripts.demo` and explain each outcome using the [architecture](architecture.md), [evaluation report](../evaluation/report.json) and [interview guide](interview_guide.md).
