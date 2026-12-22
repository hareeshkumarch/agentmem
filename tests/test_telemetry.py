from __future__ import annotations

import uuid
from collections.abc import Iterator

import pytest
from agentmem_server import telemetry
from agentmem_server.api.app import create_app
from agentmem_server.config import TelemetrySettings
from agentmem_server.db.pool import Database
from agentmem_server.domain.models import ScopeRef
from agentmem_server.domain.reads import SearchRequest
from agentmem_server.embeddings.factory import build_embedder
from agentmem_server.retrieval.tokens import build_counter
from agentmem_server.services.reads import ReadService
from agentmem_server.services.runtime import Runtime
from agentmem_server.store.log import WriteContext
from agentmem_server.store.scopes import Project
from fastapi.testclient import TestClient
from opentelemetry import trace
from opentelemetry.instrumentation.psycopg import PsycopgInstrumentor
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from .conftest import make_settings
from .helpers import remember

EXPORTER = InMemorySpanExporter()
PROVIDER = TracerProvider()
PROVIDER.add_span_processor(SimpleSpanProcessor(EXPORTER))
trace.set_tracer_provider(PROVIDER)


@pytest.fixture
def spans() -> Iterator[InMemorySpanExporter]:
    EXPORTER.clear()
    yield EXPORTER
    EXPORTER.clear()


def named(found: tuple[ReadableSpan, ...], name: str) -> list[ReadableSpan]:
    return [span for span in found if span.name == name]


def test_search_channels_are_children_of_the_search_span(
    runtime: Runtime, project: Project, spans: InMemorySpanExporter
):
    assert runtime.db.parallel_reads
    remember(runtime, project, "lives_in", "Hyderabad")
    spans.clear()
    uncached = f"where do I live {uuid.uuid4().hex}"
    ReadService(runtime).search(project, ScopeRef(user="hareesh"), SearchRequest(query=uncached), WriteContext())
    finished = spans.get_finished_spans()
    [search] = named(finished, "agentmem.search")
    channels = named(finished, "agentmem.search.channel")
    assert sorted(str(span.attributes["agentmem.channel"]) for span in channels if span.attributes) == [
        "entity",
        "linked",
        "text",
        "vector",
    ]
    for channel in channels:
        assert channel.parent is not None
        assert channel.parent.span_id == search.context.span_id
        assert channel.context.trace_id == search.context.trace_id
    [embed] = named(finished, "agentmem.embed")
    assert embed.parent is not None and embed.parent.span_id == search.context.span_id


def test_writes_record_spans_without_content(runtime: Runtime, project: Project, spans: InMemorySpanExporter):
    remember(runtime, project, "lives_in", "Secret City")
    finished = spans.get_finished_spans()
    [write] = named(finished, "agentmem.remember")
    assert write.status.is_ok
    for span in finished:
        for value in (span.attributes or {}).values():
            assert "Secret City" not in str(value)


def test_failed_writes_mark_the_span_as_an_error(runtime: Runtime, project: Project, spans: InMemorySpanExporter):
    with pytest.raises(Exception, match="not registered"):
        remember(runtime, project, "brand_new_predicate", "x", cardinality=None)
    [write] = named(spans.get_finished_spans(), "agentmem.remember")
    assert not write.status.is_ok


def test_http_requests_get_a_span_without_the_api_key(database_url: str, api_key: str, spans: InMemorySpanExporter):
    settings = make_settings(database_url, telemetry=TelemetrySettings(exporter="console"))
    runtime = Runtime(
        db=Database(settings),
        settings=settings,
        embedder=build_embedder(settings.embedding),
        extractor=None,
        counter=build_counter(settings.retrieval.token_counter),
    )
    with TestClient(create_app(runtime)) as client:
        assert client.get("/v1/scopes", headers={"Authorization": f"Bearer {api_key}"}).status_code == 200
        assert client.get("/health").status_code == 200
    finished = spans.get_finished_spans()
    server = [span for span in finished if span.kind is trace.SpanKind.SERVER]
    assert [span.attributes.get("http.route") for span in server if span.attributes] == ["/v1/scopes"]
    for span in finished:
        for value in (span.attributes or {}).values():
            assert api_key not in str(value)


def test_database_spans_carry_statements_but_not_parameters(
    database_url: str, project: Project, spans: InMemorySpanExporter
):
    instrumentor = PsycopgInstrumentor()
    instrumentor.instrument(tracer_provider=PROVIDER, skip_dep_check=True)
    try:
        settings = make_settings(database_url)
        db = Database(settings)
        db.open()
        try:
            with db.snapshot(project.id) as conn:
                row = conn.execute("SELECT name FROM projects WHERE id = %s", (project.id,)).fetchone()
            assert row is not None and row["name"] == project.name
        finally:
            db.close()
    finally:
        instrumentor.uninstrument()
    statements = [
        str(span.attributes.get("db.statement"))
        for span in spans.get_finished_spans()
        if span.attributes and span.attributes.get("db.statement")
    ]
    assert any("FROM projects WHERE id = %s" in statement for statement in statements)
    assert all(str(project.id) not in statement for statement in statements)


def test_tracing_is_off_unless_an_exporter_is_chosen():
    shutdown = telemetry.configure(TelemetrySettings())
    shutdown()
    assert TelemetrySettings().exporter == "none"
