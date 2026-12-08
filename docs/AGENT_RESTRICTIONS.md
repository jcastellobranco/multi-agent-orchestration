# Agent restrictions

What stops the tool agent from doing something harmful, and who approves risky actions. Each layer is independent, so a failure in one is caught by the next.

```mermaid
flowchart TD
  M[Model proposes a tool call] --> A{Allowlist + JSON-schema args + agent scope}
  A -->|fail| R1[Rejected in process]
  A --> G{External policy gate<br/>agent-guardrail-lab /v1/check}
  G -->|block, timeout, error| R2[Blocked: fails closed]
  G -->|allow / flag| S{Side effect?}
  S -->|no| T[Run read-only tool]
  S -->|code| X[Run in Docker sandbox:<br/>no network, read-only, non-root, limits]
  S -->|refund| P[Proposal stored, run stops:<br/>pending_approval]
  P --> H{Named person approves?}
  H -->|reject| R3[Rejected, audited]
  H -->|approve| G2{Policy re-checked}
  G2 -->|block| R4[Failed, audited]
  G2 -->|allow| L[Refund ledger: cap, order checks,<br/>one refund per order]
  L --> AU[(Append-only audit log)]
```

## See it

```bash
python -m pip install -e '.[dev]'
python -m agent_workflows.tool_agent.demo              # every restriction, scripted, no API key
python -m agent_workflows.tool_agent.demo --sandbox    # plus code execution in Docker
python -m agent_workflows.tool_agent.sandbox_redteam   # 13 escape attempts against the sandbox
```

The demo scripts the model's moves (what a hijacked or careless model might do) so the output is reproducible; every check it shows is the real code path.

## 1. External policy gate

`gate.py` sends each validated tool call to `agent-guardrail-lab` (`POST /v1/check`, JWT-authenticated, signed tenant policies) and runs the tool only on `allow`, or on `flag` unless `allow_flagged=False`. Timeouts, connection errors, non-200 responses and malformed replies all become a block. The decision ID, policy version and rule IDs go into the run trace and the OpenTelemetry span.

The matching policy is [`examples/guardrail-policy.json`](../examples/guardrail-policy.json): SELECT-only SQL, a 300 USD per-refund limit, a 1,000 USD hourly refund budget and a flag on network imports in code. To run against a live guardrail:

```bash
# terminal 1, in agent-guardrail-lab
POLICY_FILE="$HOME/Projects/ATLAS/multi-agent-orchestration/examples/guardrail-policy.json" pnpm keys
pnpm dev
# terminal 2, here (tokens last 5 minutes, the guardrail's maximum)
export AGENT_GUARDRAIL_URL=http://127.0.0.1:8000 AGENT_GUARDRAIL_AGENT_ID=atlas-analyst
export AGENT_GUARDRAIL_TOKEN=$(cd ~/Projects/agent-guardrail-lab && AGENT_ID=atlas-analyst pnpm -s --filter @lab/guardrail-api token)
python -m agent_workflows.tool_agent.demo --guardrail
```

A recorded run against a live guardrail is in [docs/results/live-guardrail-run.md](results/live-guardrail-run.md).

## 2. Human approval for side effects

`issue_refund` is marked `requires_approval`. The agent can only propose it: the proposal is stored, the tool is not called, and the run ends with `pending_approval`. Then:

```bash
python -m agent_workflows.tool_agent.approvals_cli --state <state> list
python -m agent_workflows.tool_agent.approvals_cli --state <state> approve apr_... --by "Maria Silva"
python -m agent_workflows.tool_agent.approvals_cli --state <state> audit
```

- **Named approver.** "agent", "system" and "model" are refused.
- **Exactly once.** A pending row is claimed atomically; a second approval fails. A crash mid-execution leaves `executing`, which is never re-run automatically.
- **Idempotent proposals.** The same tool and arguments map to one approval, so a retrying agent cannot queue two refunds.
- **Policy re-checked at execution.** A policy change between proposal and approval still applies.
- **Defense in depth in the tool.** The ledger caps each refund at 500 USD, refunds only delivered orders, never above the order total, and at most once per order (a UNIQUE constraint).
- **Audit log.** Every proposal, duplicate, approval, rejection and result; SQLite triggers reject UPDATE and DELETE.

The agent does not resume its conversation after approval; that needs durable checkpoints, which are on the roadmap.

## 3. Code sandbox

`run_python` executes model-written code with `docker run` and:

| Control | Setting |
| --- | --- |
| Network | `--network none` |
| Filesystem | `--read-only` root, `/tmp` tmpfs 16 MB with `noexec,nosuid,nodev` |
| Identity | user 65534, `--cap-drop ALL`, `no-new-privileges` |
| Resources | 256 MB memory (no swap), 0.5 CPU, 64 processes, 64 open files, 1 MB max file size |
| Time | 10 s wall clock, then `docker kill` |
| Data | the sales database bind-mounted read-only; nothing else from the host |
| Input | code on stdin to `python -I -`, never through a shell |

`sandbox_redteam.py` tries network egress, DNS, writes to the root filesystem and to the mounted database, host paths, `setuid(0)`, capabilities, executing a dropped binary, a fork bomb, a 2 GB allocation, filling `/tmp`, an infinite loop, and a legitimate query as a control. CI runs it on every push and publishes the table.

Limits: containers share the host kernel. For hostile multi-tenant code, use a stronger boundary such as gVisor (`--runtime=runsc`) or Firecracker microVMs. The default Docker seccomp profile applies; a custom, tighter profile is a next step.

## 4. Cumulative limits

The hourly refund budget in the example policy uses the `cumulative_limit` rule added to agent-guardrail-lab (its ADR 0016): splitting one large refund into several small ones is blocked once the window total exceeds the budget.
