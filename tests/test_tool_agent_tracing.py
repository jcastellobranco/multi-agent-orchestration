"""OpenTelemetry spans: GenAI attributes present, no prompt or document text recorded."""
import pytest

sdk = pytest.importorskip("opentelemetry.sdk.trace")
from opentelemetry import trace  # noqa: E402
from opentelemetry.sdk.trace.export import SimpleSpanProcessor  # noqa: E402
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter  # noqa: E402

from agent_workflows.tool_agent import ALL_SCOPES, ModelReply, ScriptedChat, ToolAgent, default_tools  # noqa: E402
from agent_workflows.tool_agent.data import build_database  # noqa: E402
from agent_workflows.tool_agent.model import call  # noqa: E402

EXPORTER = InMemorySpanExporter()


@pytest.fixture(autouse=True, scope="module")
def provider():
    tracer_provider = sdk.TracerProvider()
    tracer_provider.add_span_processor(SimpleSpanProcessor(EXPORTER))
    trace.set_tracer_provider(tracer_provider)
    yield


def test_spans_follow_genai_conventions_without_content(tmp_path):
    EXPORTER.clear()
    chat = ScriptedChat([ModelReply("", [call("search_handbook", query="supplier notice green coffee")], 40, 8),
                         ModelReply("Prices rise 8% (supplier-notice.md).", [], 90, 12)])
    ToolAgent(chat, default_tools(build_database(tmp_path / "s.db")), ALL_SCOPES).run("Supplier prices?")
    spans = {s.name: s for s in EXPORTER.get_finished_spans()}
    assert {"invoke_agent", "chat", "execute_tool"} <= set(spans)
    assert spans["execute_tool"].attributes["gen_ai.tool.name"] == "search_handbook"
    assert spans["invoke_agent"].attributes["agent.status"] == "answered"
    assert spans["invoke_agent"].attributes["agent.input_tokens"] == 130
    dumped = " ".join(str(dict(s.attributes)) for s in EXPORTER.get_finished_spans())
    assert "CANARY" not in dumped and "Supplier prices" not in dumped
