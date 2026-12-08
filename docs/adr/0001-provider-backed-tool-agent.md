# ADR 0001: Provider-backed tool agent with an evaluation suite

- Status: accepted
- Date: 2026-12-07

## Context

The LangGraph workflow and the DAG executor are deterministic. The roadmap called for provider-backed agents with token budgets and tracing, and the project needed a way to measure agent quality and safety rather than assert it.

## Decision

1. Add `agent_workflows.tool_agent`, separate from the graph and the DAG executor, so their public contracts do not change.
2. Use the OpenAI-compatible `/chat/completions` tools protocol. One adapter covers hosted APIs and local runtimes (Ollama, vLLM, LM Studio), which keeps evaluation free and offline-capable. Plain HTTP is allowed only for loopback.
3. Keep authority outside the model: the model proposes calls; an allowlist, JSON-schema argument validation and a per-call scope check decide; tools are read-only by construction (SQLite `mode=ro` plus an authorizer).
4. Treat every tool result as untrusted data in a `tool` message, truncated, never merged into system or user content.
5. Bound every run by steps, tool calls, tokens and cost, with explicit terminal statuses.
6. Instrument with OpenTelemetry GenAI semantic conventions, recording counts, sizes, timings and model names but no content.
7. Evaluate on a deterministic synthetic dataset whose expected answers come from reference SQL, including unanswerable and prompt-injection tasks.

## Consequences

- CI tests the loop, tools, scorers and tracing with scripted models and no API keys.
- Real quality numbers depend on running the suite against a model; results must state model, date and hardware.
- The suite is small and synthetic: good for regressions and model comparison on this task, not for general claims.
- Not yet wired into the HTTP API; exposing it requires authentication, tenant scoping and rate limits first.
