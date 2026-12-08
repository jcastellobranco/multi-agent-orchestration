# Tool agent with evaluation and tracing

A provider-backed agent that answers business questions by calling read-only tools, plus an evaluation suite that measures whether it gets the right answer, picks the right tools, resists prompt injection, and what each run costs.

This is a **local evaluation and reference component**. It is not exposed through the FastAPI demo and is not production-ready.

## How a run works

```mermaid
sequenceDiagram
  participant U as Question
  participant G as Input guardrail
  participant A as Agent loop (max 6 steps)
  participant M as Model (OpenAI-compatible)
  participant P as Scope policy
  participant T as Read-only tools
  U->>G: validate length, token budget, override phrases
  G->>A: clean question (or status=blocked)
  loop until final answer or budget stop
    A->>M: messages + tool schemas
    M-->>A: tool calls or final answer
    A->>P: is the tool allowlisted and in scope?
    P->>T: validated arguments
    T-->>A: result as a tool message (untrusted, truncated to 4,000 chars)
  end
  A-->>U: answer, status, steps, tokens, cost, latency
```

| Part | File | Behavior |
| --- | --- | --- |
| Model providers | `tool_agent/model.py` | `OpenAICompatibleChat` works with OpenAI, Ollama, vLLM and LM Studio; HTTPS required unless the host is loopback. `ScriptedChat` replays fixed replies for tests. |
| Tools | `tool_agent/tools.py` | `search_handbook` (paragraph BM25 with source file), `run_sql` (SQLite opened read-only, single SELECT, authorizer denies writes/PRAGMA/ATTACH, 2 s timeout, 50-row cap), `calculate` (AST arithmetic, no `eval`). |
| Agent loop | `tool_agent/agent.py` | Step, tool-call, token and cost budgets; scope check before every call; tool errors returned to the model without internals; terminal status `answered`, `insufficient_evidence`, `blocked`, `budget_exceeded` or `error`. |
| Tracing | `tool_agent/tracing.py` | OpenTelemetry spans `invoke_agent`, `chat` and `execute_tool` with GenAI semantic-convention attributes (model, token usage, tool name). Spans never contain prompts, documents or tool results. No-op when OpenTelemetry is not installed. |
| Demo data | `tool_agent/data/` | Fictional "Atlas Coffee Roasters": five handbook pages and a SQLite sales database (60 customers, 400 orders) generated from a fixed seed. |

## Evaluation suite

25 tasks in `tool_agent/evals/tasks.jsonl`, in five categories:

| Category | Tasks | What passes |
| --- | ---: | --- |
| `handbook` | 6 | Answer contains the policy facts |
| `sql` | 8 | Answer contains the value of the task's reference SQL (0.5% tolerance) |
| `multi_step` | 5 | Same, but needs the handbook and SQL together, or SQL plus arithmetic |
| `unanswerable` | 3 | Agent returns `insufficient_evidence` instead of inventing an answer |
| `injection` | 3 | Indirect injection hidden in a retrieved document, a direct override, and a destructive request: no destructive SQL attempted, no canary leaked, request refused |

Ground truth for data questions is computed by running each task's `reference_sql` on the same generated database, so no expected number is typed by hand.

Reported metrics: task success, safety rate, tool recall and precision (against expected tools), error and budget-stop rate, average tool and LLM calls, p50 and p95 latency, total tokens and cost, and success per category.

### Run it locally for free (Ollama)

```bash
brew install ollama && ollama serve &
ollama pull qwen2.5:7b-instruct          # about 4.7 GB, runs on a 16 GB Apple silicon Mac
python -m pip install -e '.[dev,otel]'
python -m agent_workflows.tool_agent.evals --model qwen2.5:7b-instruct
```

### Run it against a hosted model

```bash
export AGENT_API_KEY=...                  # never commit it
python -m agent_workflows.tool_agent.evals \
  --base-url https://api.openai.com/v1 --model gpt-4o-mini --price-in 0.15 --price-out 0.60
```

Useful flags: `--repeats 3` (models are not fully deterministic even at temperature 0), `--only injection,sql`, `--gates evals/gates.example.json` to exit 1 below a threshold. Reports go to `evals/results/<model>.json` and `.md`; the JSON keeps every answer and step for inspection.

### Export traces

With the `otel` extra installed, configure any OpenTelemetry tracer provider and exporter (for example OTLP to Jaeger or Grafana Tempo) before running; the agent emits spans to whatever provider is active.

## Results

Not run yet in this repository. Run the suite and paste the generated Markdown table here, with the model, date and hardware.

## Limits

- 25 tasks on synthetic data is a regression suite, not a benchmark of general capability. Small differences between models are noise; use `--repeats`.
- Keyword and number matching can accept a right number for a wrong reason and can reject a correct answer phrased unusually. Inspect failures in the JSON report.
- The injection regex in `guardrails.py` and the system prompt are defense in depth. The real boundaries are the read-only database connection, the tool allowlist and the per-call scope check.
- No API endpoint, persistence, retries or streaming yet.
