"""Provider-backed, tool-calling agent with tracing and an evaluation suite."""
from .agent import AgentBudget, Pricing, ToolAgent
from .model import ModelReply, OpenAICompatibleChat, ScriptedChat, ToolCall
from .tools import HandbookIndex, Tool, ToolError, default_tools

ALL_SCOPES = frozenset({"handbook:read", "sales:read", "math:compute"})

__all__ = ["AgentBudget", "Pricing", "ToolAgent", "ModelReply", "OpenAICompatibleChat", "ScriptedChat",
           "ToolCall", "HandbookIndex", "Tool", "ToolError", "default_tools", "ALL_SCOPES"]
