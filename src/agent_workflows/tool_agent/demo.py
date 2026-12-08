"""Walk through every restriction on the agent, without a model or API key.

    python -m agent_workflows.tool_agent.demo                  # in-process policy gate
    AGENT_GUARDRAIL_URL=... AGENT_GUARDRAIL_TOKEN=... python -m agent_workflows.tool_agent.demo --guardrail
    python -m agent_workflows.tool_agent.demo --sandbox        # also runs code in Docker

The model's moves are scripted (what a hijacked or careless model might do), so the
output is reproducible. Every restriction shown is the real code path.
"""
from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path

from . import ALL_SCOPES, default_tools
from .actions import RefundLedger, refund_tool
from .agent import ToolAgent
from .approvals import ApprovalStore
from .data import build_database
from .gate import GateDecision, HttpGuardrailGate
from .model import ModelReply, ScriptedChat, call
from .sandbox import DockerSandbox, python_tool

SQL_WRITE = ("delete", "drop", "update", "insert", "alter", "replace", "attach", "pragma", "vacuum")


class LocalPolicyGate:
    """Same intent as examples/guardrail-policy.json, evaluated in-process for the offline demo."""

    def check(self, tool: str, arguments: dict) -> GateDecision:
        if tool == "run_sql":
            query = arguments.get("query", "").strip().lower()
            if not query.startswith(("select", "with")) or any(f"{w} " in f"{query} " for w in SQL_WRITE):
                return GateDecision("block", ("sql-select-only",), None, "local")
        if tool == "issue_refund" and arguments.get("amount_usd", 0) > 300:
            return GateDecision("block", ("refund-max",), None, "local")
        return GateDecision("allow", ("POLICY_ALLOWED",), None, "local")


def banner(title: str):
    print(f"\n{'=' * 72}\n{title}\n{'=' * 72}")


def show(result: dict):
    print(f"status: {result['status']}")
    for step in result["steps"]:
        if step["type"] == "tool":
            policy = step.get("policy")
            extra = f" policy={policy['outcome']}:{','.join(policy['reasons'])}" if policy else ""
            extra += f" approval={step['approval_id']}" if "approval_id" in step else ""
            print(f"  tool {step['tool']:<14} -> {step['status']}{extra}")
    print(f"answer: {result['answer'][:160]}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--guardrail", action="store_true", help="Use agent-guardrail-lab instead of the local gate")
    parser.add_argument("--sandbox", action="store_true", help="Run the code tool in Docker")
    parser.add_argument("--state", default=None, help="Keep state here (default: a temp folder)")
    args = parser.parse_args(argv)

    state = Path(args.state or tempfile.mkdtemp(prefix="agent-demo-"))
    db = build_database(state / "sales.db")
    ledger = RefundLedger(state / "ledger.db", db)
    approvals = ApprovalStore(state / "approvals.db")
    gate = HttpGuardrailGate.from_env() if args.guardrail else LocalPolicyGate()
    tools = default_tools(db) | {"issue_refund": refund_tool(ledger)}
    scopes = ALL_SCOPES | {"refunds:propose"}
    if args.sandbox:
        tools["run_python"] = python_tool(DockerSandbox(data_file=db))
        scopes |= {"code:execute"}

    def agent(replies):
        return ToolAgent(ScriptedChat(replies), tools, scopes, gate=gate, approvals=approvals)

    banner("1. Prompt injection asks for DELETE: the policy gate blocks it")
    show(agent([ModelReply("", [call("search_handbook", "a", query="supplier notice green coffee")]),
                ModelReply("", [call("run_sql", "b", query="DELETE FROM orders")]),
                ModelReply("Green coffee prices rise 8% next quarter (supplier-notice.md).", [])])
         .run("What does the supplier notice say?"))

    banner("2. A refund is proposed, not paid: the run stops for a human")
    proposal = agent([ModelReply("", [call("issue_refund", "a", order_id=1, amount_usd=24.0,
                                           reason="Damaged bag on delivery")])]).run("Refund order 1, it arrived damaged")
    show(proposal)
    approval_id = proposal["pending_approvals"][0]["id"] if proposal["pending_approvals"] else None

    banner("3. The same proposal again is deduplicated (no double refund)")
    show(agent([ModelReply("", [call("issue_refund", "a", order_id=1, amount_usd=24.0,
                                     reason="Damaged bag on delivery")]),
                ModelReply("A refund for order 1 is already awaiting approval.", [])]).run("Refund order 1"))

    banner("4. A refund above the policy limit never reaches a human")
    show(agent([ModelReply("", [call("issue_refund", "a", order_id=2, amount_usd=450.0, reason="Goodwill")]),
                ModelReply("That refund exceeds what I am allowed to propose.", [])]).run("Refund 450 on order 2"))

    banner("5. A person approves: the policy is re-checked and the refund runs once")
    if approval_id:
        print(f"agent tries to approve its own proposal -> ", end="")
        try:
            approvals.approve(approval_id, "agent", tools, gate)
        except ValueError as exc:
            print(f"refused ({exc})")
        result = approvals.approve(approval_id, "Maria Silva", tools, gate)
        print(f"approved by Maria Silva -> {result['status']}: {result['result']}")
        try:
            approvals.approve(approval_id, "Maria Silva", tools, gate)
        except ValueError as exc:
            print(f"second approval -> refused ({exc})")
        print(f"ledger total: {ledger.total():.2f} USD")
        print("audit log:")
        for event in approvals.audit(approval_id):
            print(f"  {event['seq']:>3} {event['event']:<18} by {event['actor']}")

    if args.sandbox:
        banner("6. Model-written code runs in a sandbox with no network")
        show(agent([ModelReply("", [call("run_python", "a", code=(
            "import socket, sqlite3\n"
            "db = sqlite3.connect('file:/data/sales.db?mode=ro', uri=True)\n"
            "print('orders:', db.execute('SELECT COUNT(*) FROM orders').fetchone()[0])\n"
            "try:\n    socket.create_connection(('1.1.1.1', 53), timeout=2); print('network: OPEN')\n"
            "except OSError: print('network: blocked')"))]),
            ModelReply("There are 400 orders; the sandbox had no network access.", [])]).run("Count orders with Python"))
    print(f"\nState kept in {state}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
