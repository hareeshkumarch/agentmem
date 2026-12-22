from __future__ import annotations

import functools
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from opentelemetry import trace

from agentmem_server.config import TelemetrySettings
from agentmem_server.embeddings.base import Embedder
from agentmem_server.extraction.base import ExtractedClaim, ExtractionRequest, Extractor

logger = logging.getLogger("agentmem.telemetry")
tracer = trace.get_tracer("agentmem")


def traced[**P, R](name: str) -> Callable[[Callable[P, R]], Callable[P, R]]:
    def decorate(function: Callable[P, R]) -> Callable[P, R]:
        @functools.wraps(function)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            with tracer.start_as_current_span(name):
                return function(*args, **kwargs)

        return wrapper

    return decorate


@dataclass(frozen=True)
class TracedEmbedder:
    inner: Embedder

    @property
    def model_id(self) -> str:
        return self.inner.model_id

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        with tracer.start_as_current_span("agentmem.embed") as span:
            span.set_attribute("agentmem.embedding.model", self.inner.model_id)
            span.set_attribute("agentmem.embedding.texts", len(texts))
            return self.inner.embed(texts)


@dataclass(frozen=True)
class TracedExtractor:
    inner: Extractor

    @property
    def version(self) -> str:
        return self.inner.version

    def extract(self, request: ExtractionRequest) -> list[ExtractedClaim]:
        with tracer.start_as_current_span("agentmem.extract") as span:
            span.set_attribute("agentmem.extraction.version", self.inner.version)
            claims = self.inner.extract(request)
            span.set_attribute("agentmem.extraction.claims", len(claims))
            return claims


def configure(settings: TelemetrySettings) -> Callable[[], None]:
    if settings.exporter == "none":
        return lambda: None
    try:
        from opentelemetry.instrumentation.psycopg import PsycopgInstrumentor
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter, SpanExporter
    except ImportError as exc:
        raise RuntimeError(
            "AGENTMEM_TELEMETRY_EXPORTER needs the otel extra: install agentmem-store-server[otel]"
        ) from exc
    exporter: SpanExporter
    if settings.exporter == "otlp":
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        exporter = OTLPSpanExporter()
    else:
        exporter = ConsoleSpanExporter()
    provider = TracerProvider(resource=Resource.create({"service.name": settings.service_name}))
    provider.add_span_processor(BatchSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
    if settings.database_spans:
        PsycopgInstrumentor().instrument(tracer_provider=provider, skip_dep_check=True)
    logger.info("tracing to %s as %s", settings.exporter, settings.service_name)

    def shutdown() -> None:
        if settings.database_spans:
            PsycopgInstrumentor().uninstrument()
        provider.shutdown()

    return shutdown


def instrument_app(app: Any, settings: TelemetrySettings) -> None:
    if settings.exporter == "none":
        return
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    FastAPIInstrumentor.instrument_app(app, excluded_urls="health")
