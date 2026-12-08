"""Review agent proposals.

    python -m agent_workflows.tool_agent.approvals_cli list
    python -m agent_workflows.tool_agent.approvals_cli approve apr_123 --by "Maria Silva"
    python -m agent_workflows.tool_agent.approvals_cli reject apr_123 --by "Maria Silva" --note "duplicate"
    python -m agent_workflows.tool_agent.approvals_cli audit [apr_123]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .actions import RefundLedger, refund_tool
from .approvals import ApprovalError, ApprovalStore
from .gate import HttpGuardrailGate


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--state", default=".agent-state", help="Folder with approvals.db, ledger.db and sales.db")
    parser.add_argument("--guardrail", action="store_true", help="Re-check policy with agent-guardrail-lab (env vars)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list")
    for name in ("approve", "reject"):
        cmd = sub.add_parser(name)
        cmd.add_argument("approval_id")
        cmd.add_argument("--by", required=True, help="Your name; recorded in the audit log")
        cmd.add_argument("--note", default="")
    audit = sub.add_parser("audit")
    audit.add_argument("approval_id", nargs="?")
    args = parser.parse_args(argv)

    state = Path(args.state)
    store = ApprovalStore(state / "approvals.db")
    try:
        if args.command == "list":
            rows = store.list("pending")
            for row in rows:
                print(f"{row['id']}  {row['tool']}  {row['arguments']}  (run {row['run_id'][:8]}, {row['requested_at']})")
            if not rows:
                print("No pending approvals.")
        elif args.command == "audit":
            for event in store.audit(args.approval_id):
                print(f"{event['seq']:>4}  {event['at']}  {event['approval_id']}  {event['event']:<18} {event['actor']}"
                      f"  {event['detail']}")
        elif args.command == "reject":
            print(json.dumps(store.reject(args.approval_id, args.by, args.note), indent=2))
        else:
            ledger = RefundLedger(state / "ledger.db", state / "sales.db")
            gate = HttpGuardrailGate.from_env() if args.guardrail else None
            print(json.dumps(store.approve(args.approval_id, args.by, {"issue_refund": refund_tool(ledger)}, gate),
                             indent=2))
    except ApprovalError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
