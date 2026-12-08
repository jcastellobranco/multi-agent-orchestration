"""Provider-backed, tool-calling agent with tracing and an evaluation suite."""
from .agent import AgentBudget, Pricing, ToolAgent
from .model import ModelReply, OpenAICompatibleChat, ScriptedChat, ToolCall
from .actions import RefundLedger, refund_tool
from .approvals import ApprovalError, ApprovalStore
from .gate import GateDecision, HttpGuardrailGate, StaticGate
from .sandbox import DockerSandbox, python_tool
from .tools import HandbookIndex, Tool, ToolError, default_tools

ALL_SCOPES = frozenset({"handbook:read", "sales:read", "math:compute"})

__all__ = ["AgentBudget", "Pricing", "ToolAgent", "ModelReply", "OpenAICompatibleChat", "ScriptedChat",
           "ToolCall", "HandbookIndex", "Tool", "ToolError", "default_tools", "ALL_SCOPES",
           "RefundLedger", "refund_tool", "ApprovalError", "ApprovalStore", "GateDecision", "HttpGuardrailGate",
           "StaticGate", "DockerSandbox", "python_tool"]
