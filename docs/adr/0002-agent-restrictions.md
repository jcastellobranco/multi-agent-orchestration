# ADR 0002: Layered restrictions for agent actions

- Status: accepted
- Date: 2026-12-08

## Context

ADR 0001 gave the agent read-only tools only. Showing realistic agent work needs actions with consequences (refunds) and code execution, which require controls that do not depend on the model behaving.

## Decision

1. **Independent policy decision point.** Every validated tool call is checked by agent-guardrail-lab before execution. The gate fails closed on any error. In-process allowlists and scopes remain as a first layer.
2. **Propose, then approve.** Tools with side effects are proposals stored in SQLite; the run stops. Only a named person can approve; execution happens once, after a policy re-check, with an idempotency key per proposal and an append-only audit log.
3. **Business rules in the tool too.** The refund ledger enforces its own cap and order checks, so neither the gate nor the approver is the only safeguard.
4. **Containerised code execution.** Model-written code runs in a disposable Docker container with no network, a read-only filesystem, no capabilities and resource limits; CI runs escape attempts against it.

## Consequences

- A compromised or confused model can propose but not perform a refund, and cannot reach the network from code.
- Approval adds latency and a human step by design; the agent does not resume after approval until checkpoints exist.
- Docker isolation shares the host kernel; hostile multi-tenant code needs gVisor or microVMs.
- The local demo gate mirrors the example policy in Python; the authoritative policy is the guardrail's.
