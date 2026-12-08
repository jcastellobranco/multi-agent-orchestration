"""External policy gate: ask agent-guardrail-lab before every tool call.

The agent's own allowlist and scopes stay in place; the gate adds a second, independent
decision made outside the agent process with signed tenant policies and an audit trail.
Any failure (timeout, HTTP error, malformed reply) is a block: the gate fails closed.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Protocol
from urllib.parse import urlsplit

import httpx

LOOPBACK = {"localhost", "127.0.0.1", "::1"}
OUTCOMES = {"allow", "flag", "block"}


@dataclass(frozen=True)
class GateDecision:
    outcome: str
    reasons: tuple[str, ...] = ()
    decision_id: str | None = None
    policy: str | None = None

    def to_trace(self) -> dict:
        return {"outcome": self.outcome, "reasons": list(self.reasons),
                "decision_id": self.decision_id, "policy": self.policy}


class Gate(Protocol):
    def check(self, tool: str, arguments: dict) -> GateDecision: ...


def _closed(code: str) -> GateDecision:
    return GateDecision("block", (code,), None, None)


@dataclass
class HttpGuardrailGate:
    """Client for agent-guardrail-lab `POST /v1/check`."""
    base_url: str
    token: str
    agent_id: str
    timeout_s: float = 0.5
    transport: httpx.BaseTransport | None = None

    def __post_init__(self):
        parsed = urlsplit(self.base_url)
        if parsed.username or parsed.password or not parsed.hostname:
            raise ValueError("Invalid guardrail URL")
        if parsed.scheme != "https" and not (parsed.scheme == "http" and parsed.hostname in LOOPBACK):
            raise ValueError("Guardrail must use HTTPS unless it is on localhost")
        if not self.token:
            raise ValueError("Guardrail token is required")
        self.base_url = self.base_url.rstrip("/")

    @classmethod
    def from_env(cls) -> "HttpGuardrailGate":
        return cls(os.environ["AGENT_GUARDRAIL_URL"], os.environ["AGENT_GUARDRAIL_TOKEN"],
                   os.getenv("AGENT_GUARDRAIL_AGENT_ID", "atlas-analyst"))

    def check(self, tool: str, arguments: dict) -> GateDecision:
        payload = {"agentId": self.agent_id, "tool": tool, "arguments": arguments}
        try:
            with httpx.Client(timeout=self.timeout_s, transport=self.transport, trust_env=False) as client:
                response = client.post(f"{self.base_url}/v1/check", json=payload,
                                       headers={"Authorization": f"Bearer {self.token}"})
        except httpx.TimeoutException:
            return _closed("GUARDRAIL_TIMEOUT")
        except httpx.HTTPError:
            return _closed("GUARDRAIL_UNREACHABLE")
        if response.status_code != 200:
            return _closed(f"GUARDRAIL_HTTP_{response.status_code}")
        try:
            body = response.json()
            outcome = body["outcome"]
            reasons = tuple(r.get("ruleId") or r["code"] for r in body.get("reasons", []))
        except (ValueError, KeyError, TypeError, AttributeError):
            return _closed("GUARDRAIL_BAD_RESPONSE")
        if outcome not in OUTCOMES:
            return _closed("GUARDRAIL_BAD_RESPONSE")
        return GateDecision(outcome, reasons, body.get("decisionId"),
                            f"{body.get('policyId')}@{body.get('policyVersion')}")


@dataclass
class StaticGate:
    """Deterministic gate for tests and offline demos: maps tool names to outcomes."""
    outcomes: dict[str, str] = field(default_factory=dict)
    default: str = "allow"
    calls: list[tuple[str, dict]] = field(default_factory=list)

    def check(self, tool: str, arguments: dict) -> GateDecision:
        self.calls.append((tool, dict(arguments)))
        outcome = self.outcomes.get(tool, self.default)
        return GateDecision(outcome, (f"STATIC_{outcome.upper()}",), None, "static")
