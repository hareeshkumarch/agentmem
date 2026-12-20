from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from functools import partial
from uuid import UUID

from pydantic import Field

from agentmem_server.domain.errors import ProviderError
from agentmem_server.domain.models import FactFilter, FactView, Model, ScopeRef, TimeFilter
from agentmem_server.domain.values import ensure_aware
from agentmem_server.retrieval.packing import fact_line, pack
from agentmem_server.retrieval.search import SearchHit, predecessors, search_facts
from agentmem_server.services.expiry import sweep_expired
from agentmem_server.services.runtime import Runtime
from agentmem_server.store import facts as fact_store
from agentmem_server.store.changes import current_version
from agentmem_server.store.log import WriteContext, record_read, register_run
from agentmem_server.store.scopes import Project, resolve_scope, visible_scope_ids
from agentmem_server.telemetry import traced

logger = logging.getLogger("agentmem.reads")


class SearchRequest(Model):
    query: str = Field(min_length=1, max_length=10_000)
    time: TimeFilter = Field(default_factory=TimeFilter)
    k: int | None = Field(default=None, ge=1)
    filters: FactFilter | None = None


class SearchResponse(Model):
    hits: list[SearchHit]
    read_id: str
    memory_version: str
    degraded: list[str] = Field(default_factory=list)


class ContextRequest(Model):
    query: str = Field(min_length=1, max_length=10_000)
    time: TimeFilter = Field(default_factory=TimeFilter)
    token_budget: int = Field(ge=1, le=200_000)
    k: int | None = Field(default=None, ge=1)
    filters: FactFilter | None = None


class ContextResponse(Model):
    text: str
    tokens: int
    token_counter: str
    facts: list[FactView]
    omitted: int
    read_id: str
    memory_version: str
    degraded: list[str] = Field(default_factory=list)


def _normalized(time: TimeFilter) -> TimeFilter:
    return TimeFilter(
        as_of=ensure_aware(time.as_of) if time.as_of else None,
        known_at=ensure_aware(time.known_at) if time.known_at else None,
        include_history=time.include_history,
    )


class ReadService:
    def __init__(self, runtime: Runtime) -> None:
        self._rt = runtime

    def _k(self, requested: int | None) -> int:
        settings = self._rt.settings.retrieval
        return min(requested or settings.default_k, settings.max_k)

    def _query_vector(self, query: str) -> tuple[Sequence[float] | None, list[str]]:
        try:
            return self._rt.embedder.embed([query])[0], []
        except ProviderError as exc:
            logger.warning("embedding failed, searching without vectors: %s", exc)
            return None, [f"vector search skipped: {exc}"]

    def _prepare(self, project: Project, scope: ScopeRef, ctx: WriteContext) -> tuple[UUID, list[UUID]]:
        with self._rt.db.transaction(project.id) as conn:
            scope_id = resolve_scope(conn, project, scope, create=True)
            visible = visible_scope_ids(conn, scope_id)
            register_run(conn, project.id, ctx)
            if self._rt.settings.retrieval.expire_on_read:
                sweep_expired(conn, project.id, visible, ctx)
        return scope_id, list(visible)

    @traced("agentmem.search")
    def search(self, project: Project, scope: ScopeRef, request: SearchRequest, ctx: WriteContext) -> SearchResponse:
        time = _normalized(request.time)
        vector, degraded = self._query_vector(request.query)
        scope_id, visible = self._prepare(project, scope, ctx)
        with self._rt.db.snapshot(project.id) as conn:
            hits = search_facts(
                conn,
                visible=visible,
                query=request.query,
                time=time,
                k=self._k(request.k),
                model=self._rt.embedder.model_id,
                vector=vector,
                index_dimensions=self._rt.vector_indexes.dimensions_for(self._rt.embedder.model_id),
                iterative_scan=self._rt.vector_indexes.iterative_scan,
                filters=request.filters,
                settings=self._rt.settings.retrieval,
                reference_time=time.as_of or time.known_at or datetime.now(UTC),
                numbers_must_match=self._rt.entity_thresholds.numbers_must_match,
                run=partial(self._rt.db.run_in_snapshot, conn),
            )
            read_id = record_read(
                conn,
                project_id=project.id,
                scope_id=scope_id,
                ctx=ctx,
                query=request.query,
                as_of=time.as_of,
                known_at=time.known_at,
                fact_ids=[hit.fact.id for hit in hits],
            )
            return SearchResponse(
                hits=hits, read_id=str(read_id), memory_version=current_version(conn).encode(), degraded=degraded
            )

    @traced("agentmem.context")
    def context(self, project: Project, scope: ScopeRef, request: ContextRequest, ctx: WriteContext) -> ContextResponse:
        time = _normalized(request.time)
        vector, degraded = self._query_vector(request.query)
        retrieval = self._rt.settings.retrieval
        reference = time.as_of or time.known_at or datetime.now(UTC)
        scope_id, visible = self._prepare(project, scope, ctx)
        with self._rt.db.snapshot(project.id) as conn:
            hits = search_facts(
                conn,
                visible=visible,
                query=request.query,
                time=time,
                k=self._k(request.k or retrieval.max_k),
                model=self._rt.embedder.model_id,
                vector=vector,
                index_dimensions=self._rt.vector_indexes.dimensions_for(self._rt.embedder.model_id),
                iterative_scan=self._rt.vector_indexes.iterative_scan,
                filters=request.filters,
                settings=retrieval,
                reference_time=reference,
                numbers_must_match=self._rt.entity_thresholds.numbers_must_match,
                run=partial(self._rt.db.run_in_snapshot, conn),
            )
            facts = [hit.fact for hit in hits]
            previous = predecessors(conn, facts, time)
            sources = fact_store.sources_for(conn, [fact.id for fact in facts])
            lines = {
                fact.id: fact_line(
                    fact,
                    sources.get(fact.id, []),
                    previous.get(fact.id),
                    reference,
                    retrieval.change_note_window_days,
                )
                for fact in facts
            }
            header = f"Memory as of {reference.date().isoformat()}:"
            packed = pack(facts, lines, header=header, budget=request.token_budget, counter=self._rt.counter)
            chosen = [fact for fact in facts if fact.id in set(packed.fact_ids)]
            read_id = record_read(
                conn,
                project_id=project.id,
                scope_id=scope_id,
                ctx=ctx,
                query=request.query,
                as_of=time.as_of,
                known_at=time.known_at,
                fact_ids=packed.fact_ids,
            )
            return ContextResponse(
                memory_version=current_version(conn).encode(),
                degraded=degraded,
                text=packed.text,
                tokens=packed.tokens,
                token_counter=self._rt.counter.name,
                facts=chosen,
                omitted=packed.omitted,
                read_id=str(read_id),
            )
