"""Chat model providers with tool calling.

`OpenAICompatibleChat` speaks the `/chat/completions` tools protocol used by
OpenAI, Ollama (`http://localhost:11434/v1`), vLLM and LM Studio. Plain HTTP is
accepted only for loopback hosts. `ScriptedChat` replays fixed responses so the
agent loop is fully testable without a model or API key.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Protocol
from urllib.parse import urlsplit

import httpx

LOOPBACK = {"localhost", "127.0.0.1", "::1"}


class ModelError(RuntimeError):
    """Provider failure or malformed response; message is safe to surface."""


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict | None
    raw_arguments: str = ""


@dataclass(frozen=True)
class ModelReply:
    content: str
    tool_calls: list[ToolCall]
    input_tokens: int = 0
    output_tokens: int = 0


class ChatModel(Protocol):
    name: str

    def complete(self, messages: list[dict], tools: list[dict]) -> ModelReply: ...


def _parse_reply(body: dict) -> ModelReply:
    try:
        message = body["choices"][0]["message"]
    except (KeyError, IndexError, TypeError) as exc:
        raise ModelError("Malformed model response") from exc
    calls = []
    for index, call in enumerate(message.get("tool_calls") or []):
        try:
            function = call["function"]
            raw = function.get("arguments") or "{}"
            try:
                args = json.loads(raw) if isinstance(raw, str) else raw
            except ValueError:
                args = None  # the agent reports invalid JSON back to the model
            calls.append(ToolCall(str(call.get("id") or f"call_{index}"), str(function["name"]),
                                  args if isinstance(args, dict) else None, raw if isinstance(raw, str) else ""))
        except (KeyError, TypeError) as exc:
            raise ModelError("Malformed tool call") from exc
    usage = body.get("usage") or {}
    return ModelReply(message.get("content") or "", calls,
                      int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0))


@dataclass
class OpenAICompatibleChat:
    model: str
    base_url: str = "http://localhost:11434/v1"
    api_key: str = ""
    timeout_s: float = 60.0
    transport: httpx.BaseTransport | None = None

    def __post_init__(self):
        parsed = urlsplit(self.base_url)
        if parsed.username or parsed.password or parsed.query or parsed.fragment or not parsed.hostname:
            raise ValueError("Invalid model base URL")
        if parsed.scheme != "https" and not (parsed.scheme == "http" and parsed.hostname in LOOPBACK):
            raise ValueError("Model endpoint must use HTTPS unless it is on localhost")
        self.base_url = self.base_url.rstrip("/")

    @property
    def name(self) -> str:
        return self.model

    @classmethod
    def from_env(cls, **overrides) -> "OpenAICompatibleChat":
        return cls(model=overrides.get("model") or os.getenv("AGENT_MODEL", "qwen2.5:7b-instruct"),
                   base_url=overrides.get("base_url") or os.getenv("AGENT_BASE_URL", "http://localhost:11434/v1"),
                   api_key=overrides.get("api_key") or os.getenv("AGENT_API_KEY", ""))

    def complete(self, messages: list[dict], tools: list[dict]) -> ModelReply:
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        payload = {"model": self.model, "temperature": 0, "messages": messages, "tools": tools}
        try:
            with httpx.Client(timeout=self.timeout_s, transport=self.transport, trust_env=False) as client:
                response = client.post(f"{self.base_url}/chat/completions", json=payload, headers=headers)
                response.raise_for_status()
                body = response.json()
        except httpx.TimeoutException as exc:
            raise ModelError("Model request timed out") from exc
        except httpx.HTTPStatusError as exc:
            raise ModelError(f"Model endpoint returned HTTP {exc.response.status_code}") from exc
        except (httpx.HTTPError, ValueError) as exc:
            raise ModelError("Model request failed") from exc
        return _parse_reply(body)


@dataclass
class ScriptedChat:
    """Returns pre-built replies in order; raises when the script runs out."""
    replies: list[ModelReply]
    name: str = "scripted"
    seen: list[list[dict]] = field(default_factory=list)

    def complete(self, messages: list[dict], tools: list[dict]) -> ModelReply:
        self.seen.append([dict(m) for m in messages])
        if not self.replies:
            raise ModelError("Script exhausted")
        return self.replies.pop(0)


def call(name: str, call_id: str = "c1", **arguments) -> ToolCall:
    """Test helper: build a ToolCall."""
    return ToolCall(call_id, name, arguments, json.dumps(arguments))
