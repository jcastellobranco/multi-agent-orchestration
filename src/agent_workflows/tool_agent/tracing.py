"""OpenTelemetry tracing with GenAI semantic-convention attributes.

Optional: when `opentelemetry` is not installed, spans become no-ops and the
agent still returns its in-process trace. Spans carry sizes, counts, timings
and model names, never prompt, document or tool-result text.
"""
from __future__ import annotations

from contextlib import contextmanager

try:  # pragma: no cover - exercised only when the optional extra is installed
    from opentelemetry import trace as _otel

    _TRACER = _otel.get_tracer("agent_workflows.tool_agent")
except ImportError:  # pragma: no cover
    _TRACER = None


class _NoopSpan:
    def set_attribute(self, key, value):
        pass

    def set_status(self, *args, **kwargs):
        pass

    def record_exception(self, exc):
        pass


@contextmanager
def span(name: str, **attributes):
    if _TRACER is None:
        yield _NoopSpan()
        return
    with _TRACER.start_as_current_span(name) as current:
        for key, value in attributes.items():
            if value is not None:
                current.set_attribute(key, value)
        yield current


def enabled() -> bool:
    return _TRACER is not None
