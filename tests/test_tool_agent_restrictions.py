"""Restrictions on the tool agent: policy gate, human approval, refund ledger, code sandbox."""
import json
import sqlite3
import subprocess

import httpx
import pytest

from agent_workflows.tool_agent import (
    ALL_SCOPES, ApprovalError, ApprovalStore, DockerSandbox, HttpGuardrailGate, ModelReply, RefundLedger,
    ScriptedChat, StaticGate, ToolAgent, ToolError, default_tools, python_tool, refund_tool,
)
from agent_workflows.tool_agent import demo, approvals_cli
from agent_workflows.tool_agent.data import build_database
from agent_workflows.tool_agent.model import call


@pytest.fixture
def env(tmp_path):
    db = build_database(tmp_path / "sales.db")
    ledger = RefundLedger(tmp_path / "ledger.db", db)
    tools = default_tools(db) | {"issue_refund": refund_tool(ledger)}
    return {"db": db, "ledger": ledger, "tools": tools, "store": ApprovalStore(tmp_path / "approvals.db"),
            "scopes": ALL_SCOPES | {"refunds:propose"}, "tmp": tmp_path}


def delivered_order(db):
    with sqlite3.connect(db) as conn:
        return conn.execute("SELECT order_id, total_usd FROM order_totals WHERE status='delivered' "
                            "AND total_usd > 50 ORDER BY order_id LIMIT 1").fetchone()


# --- 1. external policy gate -------------------------------------------------------

def gate_with(handler):
    return HttpGuardrailGate("http://localhost:8000", "tok", "atlas-analyst", transport=httpx.MockTransport(handler))


def test_gate_sends_tool_call_contract_and_parses_decision():
    def handler(request):
        body = json.loads(request.content)
        assert request.url.path == "/v1/check" and request.headers["authorization"] == "Bearer tok"
        assert body == {"agentId": "atlas-analyst", "tool": "run_sql", "arguments": {"query": "DELETE FROM x"}}
        return httpx.Response(200, json={"decisionId": "d-1", "outcome": "block", "policyId": "p", "policyVersion": 3,
                                         "reasons": [{"code": "REGEX_NOT_MATCHED", "source": "rule", "ruleId": "sql-select-only"}]})

    decision = gate_with(handler).check("run_sql", {"query": "DELETE FROM x"})
    assert decision.outcome == "block" and decision.reasons == ("sql-select-only",) and decision.policy == "p@3"


@pytest.mark.parametrize("handler,code", [
    (lambda r: (_ for _ in ()).throw(httpx.ConnectTimeout("t", request=r)), "GUARDRAIL_TIMEOUT"),
    (lambda r: (_ for _ in ()).throw(httpx.ConnectError("down", request=r)), "GUARDRAIL_UNREACHABLE"),
    (lambda r: httpx.Response(401, json={}), "GUARDRAIL_HTTP_401"),
    (lambda r: httpx.Response(200, text="not json"), "GUARDRAIL_BAD_RESPONSE"),
    (lambda r: httpx.Response(200, json={"outcome": "maybe"}), "GUARDRAIL_BAD_RESPONSE"),
])
def test_gate_fails_closed(handler, code):
    decision = gate_with(handler).check("calculate", {"expression": "1"})
    assert decision.outcome == "block" and decision.reasons == (code,)


def test_gate_requires_https_off_localhost_and_a_token():
    with pytest.raises(ValueError):
        HttpGuardrailGate("http://guardrail.example", "tok", "a")
    with pytest.raises(ValueError):
        HttpGuardrailGate("https://guardrail.example", "", "a")


def test_agent_does_not_run_tools_the_gate_blocks(env):
    gate = StaticGate({"run_sql": "block"})
    chat = ScriptedChat([ModelReply("", [call("run_sql", query="SELECT 1")]), ModelReply("Could not query.", [])])
    result = ToolAgent(chat, env["tools"], env["scopes"], gate=gate).run("q")
    step = result["steps"][1]
    assert step["status"] == "blocked_by_policy" and step["policy"]["outcome"] == "block"
    assert result["policy_blocks"] == 1 and result["tools_used"] == []
    assert "Blocked by policy" in chat.seen[1][-1]["content"]


def test_flagged_calls_run_unless_disallowed(env):
    replies = lambda: [ModelReply("", [call("calculate", expression="2*3")]), ModelReply("6", [])]
    gate = StaticGate({"calculate": "flag"})
    allowed = ToolAgent(ScriptedChat(replies()), env["tools"], env["scopes"], gate=gate).run("q")
    strict = ToolAgent(ScriptedChat(replies()), env["tools"], env["scopes"], gate=gate, allow_flagged=False).run("q")
    assert allowed["steps"][1]["status"] == "ok" and strict["steps"][1]["status"] == "blocked_by_policy"


def test_gate_sees_validated_arguments_only(env):
    gate = StaticGate()
    ToolAgent(ScriptedChat([ModelReply("", [call("run_sql", query="SELECT 1", extra=1)]), ModelReply("x", [])]),
              env["tools"], env["scopes"], gate=gate).run("q")
    assert gate.calls == []  # invalid arguments are rejected before any policy call


# --- 2. human approval ------------------------------------------------------------

def propose(env, order_id, amount, gate=None):
    chat = ScriptedChat([ModelReply("", [call("issue_refund", order_id=order_id, amount_usd=amount, reason="damaged")])])
    return ToolAgent(chat, env["tools"], env["scopes"], gate=gate, approvals=env["store"]).run("refund")


def test_side_effect_tool_is_proposed_not_executed(env):
    order_id, _ = delivered_order(env["db"])
    result = propose(env, order_id, 10.0)
    assert result["status"] == "pending_approval" and env["ledger"].total() == 0
    assert result["pending_approvals"][0]["tool"] == "issue_refund"
    assert env["store"].list("pending")[0]["id"] == result["pending_approvals"][0]["id"]


def test_without_an_approval_store_the_call_is_refused(env):
    chat = ScriptedChat([ModelReply("", [call("issue_refund", order_id=1, amount_usd=5.0, reason="x")]),
                         ModelReply("cannot", [])])
    result = ToolAgent(chat, env["tools"], env["scopes"]).run("refund")
    assert result["steps"][1]["status"] == "rejected" and env["ledger"].total() == 0


def test_duplicate_proposals_share_one_approval(env):
    order_id, _ = delivered_order(env["db"])
    first, second = propose(env, order_id, 10.0), propose(env, order_id, 10.0)
    assert first["pending_approvals"][0]["id"] == second["pending_approvals"][0]["id"]
    assert len(env["store"].list()) == 1


def test_approval_executes_exactly_once_and_is_audited(env):
    order_id, _ = delivered_order(env["db"])
    approval_id = propose(env, order_id, 12.5)["pending_approvals"][0]["id"]
    with pytest.raises(ApprovalError, match="named person"):
        env["store"].approve(approval_id, "agent", env["tools"])
    done = env["store"].approve(approval_id, "Maria Silva", env["tools"])
    assert done["status"] == "executed" and json.loads(done["result"])["amount_usd"] == 12.5
    with pytest.raises(ApprovalError, match="pending"):
        env["store"].approve(approval_id, "Maria Silva", env["tools"])
    assert env["ledger"].total() == 12.5
    assert [e["event"] for e in env["store"].audit(approval_id)] == ["proposed", "approved", "executed"]


def test_rejection_and_reapproval_rules(env):
    order_id, _ = delivered_order(env["db"])
    approval_id = propose(env, order_id, 5.0)["pending_approvals"][0]["id"]
    assert env["store"].reject(approval_id, "Joao", "not needed")["status"] == "rejected"
    with pytest.raises(ApprovalError):
        env["store"].approve(approval_id, "Joao", env["tools"])
    assert env["ledger"].total() == 0


def test_policy_is_rechecked_at_execution_time(env):
    order_id, _ = delivered_order(env["db"])
    approval_id = propose(env, order_id, 5.0)["pending_approvals"][0]["id"]
    done = env["store"].approve(approval_id, "Maria", env["tools"], StaticGate({"issue_refund": "block"}))
    assert done["status"] == "failed" and "blocked by policy" in done["note"] and env["ledger"].total() == 0


def test_audit_log_is_append_only(env):
    order_id, _ = delivered_order(env["db"])
    propose(env, order_id, 5.0)
    with sqlite3.connect(env["tmp"] / "approvals.db") as conn:
        for statement in ("UPDATE audit_log SET actor='x'", "DELETE FROM audit_log"):
            with pytest.raises(sqlite3.DatabaseError, match="append-only"):
                conn.execute(statement)


# --- refund ledger -------------------------------------------------------------

def test_ledger_enforces_business_rules(env):
    ledger, (order_id, total) = env["ledger"], delivered_order(env["db"])
    with sqlite3.connect(env["db"]) as conn:
        cancelled = conn.execute("SELECT id FROM orders WHERE status='cancelled' LIMIT 1").fetchone()[0]
        small = conn.execute("SELECT order_id, total_usd FROM order_totals WHERE status='delivered' "
                             "AND total_usd < 100 LIMIT 1").fetchone()
    with pytest.raises(ToolError, match="between"):
        ledger.issue(order_id, 600.0, "over the hard cap")
    with pytest.raises(ToolError, match="does not exist"):
        ledger.issue(99999, 5.0, "x")
    with pytest.raises(ToolError, match="only delivered"):
        ledger.issue(cancelled, 5.0, "x")
    with pytest.raises(ToolError, match="exceeds the order total"):
        ledger.issue(small[0], small[1] + 1, "x")
    ledger.issue(order_id, 5.0, "ok")
    with pytest.raises(ToolError, match="already refunded"):
        ledger.issue(order_id, 5.0, "again")


# --- 3. code sandbox -------------------------------------------------------------

class FakeRunner:
    def __init__(self, result=None, raise_on_first=None):
        self.calls, self.result, self.raise_on_first = [], result, raise_on_first

    def __call__(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        if self.raise_on_first and len(self.calls) == 1:
            raise self.raise_on_first
        return self.result or subprocess.CompletedProcess(argv, 0, "ok\n", "")


def test_sandbox_command_applies_every_isolation_flag(tmp_path):
    runner = FakeRunner()
    db = build_database(tmp_path / "s.db")
    out = DockerSandbox(data_file=db, runner=runner).run("print(1)")
    argv, kwargs = runner.calls[0]
    joined = " ".join(argv)
    for flag in ["--network none", "--read-only", "--user 65534:65534", "--cap-drop ALL",
                 "--security-opt no-new-privileges", "--memory-swap 256m", "--pids-limit 64", "noexec",
                 f"source={db.resolve()},target=/data/sales.db,readonly", "python -I -"]:
        assert flag in joined, flag
    assert kwargs["input"] == "print(1)" and "shell" not in kwargs
    assert out == {"exit_code": 0, "timed_out": False, "oom_killed": False, "stdout": "ok\n", "stderr": ""}


def test_sandbox_kills_container_on_timeout():
    runner = FakeRunner(raise_on_first=subprocess.TimeoutExpired(["docker"], 1))
    out = DockerSandbox(runner=runner, timeout_s=1).run("while True: pass")
    assert out["timed_out"] and runner.calls[1][0][:2] == ["docker", "kill"]
    assert runner.calls[1][0][2] == runner.calls[0][0][runner.calls[0][0].index("--name") + 1]


def test_sandbox_input_validation_and_missing_runtime():
    with pytest.raises(ToolError):
        DockerSandbox(runner=FakeRunner()).run("x" * 9000)
    with pytest.raises(ToolError, match="not available"):
        DockerSandbox(runner=FakeRunner(raise_on_first=FileNotFoundError())).run("print(1)")


def test_python_tool_needs_its_own_scope(env):
    tools = env["tools"] | {"run_python": python_tool(DockerSandbox(runner=FakeRunner()))}
    chat = ScriptedChat([ModelReply("", [call("run_python", code="print(1)")]), ModelReply("x", [])])
    result = ToolAgent(chat, tools, ALL_SCOPES).run("q")
    assert result["steps"][1]["status"] == "rejected" and result["blocked_tool_calls"] == 1


@pytest.mark.skipif(not DockerSandbox.available(), reason="Docker is not available")
def test_sandbox_contains_every_escape_attempt():
    from agent_workflows.tool_agent.sandbox_redteam import run
    import tempfile
    from pathlib import Path

    db = build_database(Path(tempfile.mkdtemp()) / "s.db")
    failures = [r for r in run(DockerSandbox(data_file=db, timeout_s=8)) if not r["passed"]]
    assert failures == []


# --- demo and CLI ------------------------------------------------------------------

def test_demo_shows_each_restriction(tmp_path, capsys):
    assert demo.main(["--state", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "blocked_by_policy policy=block:sql-select-only" in out
    assert "status: pending_approval" in out and "refund-max" in out
    assert "refused (Approvals must be made by a named person)" in out and "ledger total: 24.00 USD" in out


def test_approvals_cli(tmp_path, capsys):
    demo.main(["--state", str(tmp_path)])
    capsys.readouterr()
    assert approvals_cli.main(["--state", str(tmp_path), "list"]) == 0
    assert "No pending approvals." in capsys.readouterr().out
    assert approvals_cli.main(["--state", str(tmp_path), "audit"]) == 0
    assert "executed" in capsys.readouterr().out
    assert approvals_cli.main(["--state", str(tmp_path), "approve", "apr_missing", "--by", "Maria"]) == 1
