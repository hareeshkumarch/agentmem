from __future__ import annotations

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Response
from pydantic import Field

from agentmem_server.api.deps import ContextDep, ProjectDep, ScopeQueryDep, ServicesDep
from agentmem_server.api.errors import ERROR_RESPONSES
from agentmem_server.api.idempotency import WriteContextDep, run_once
from agentmem_server.domain.enums import FactStatus, ScopeKind
from agentmem_server.domain.inputs import CorrectionInput, EpisodeInput, FactInput, RetractionInput
from agentmem_server.domain.models import EpisodeView, FactView, Model, ScopeRef, TimeFilter, WriteResult
from agentmem_server.domain.reads import ContextRequest, ContextResponse, SearchRequest, SearchResponse
from agentmem_server.domain.values import ensure_aware
from agentmem_server.domain.writes import BatchResult
from agentmem_server.store import facts as fact_store
from agentmem_server.store.episodes import get_episode, list_episodes
from agentmem_server.store.predicates import predicate_name
from agentmem_server.store.scopes import resolve_scope, visible_scope_ids

router = APIRouter(prefix="/v1", responses=ERROR_RESPONSES)


class EpisodeBody(Model):
    scope: ScopeRef = Field(default_factory=ScopeRef)
    episode: EpisodeInput


class FactBody(Model):
    scope: ScopeRef = Field(default_factory=ScopeRef)
    fact: FactInput


class BatchBody(Model):
    scope: ScopeRef = Field(default_factory=ScopeRef)
    facts: list[FactInput] = Field(min_length=1)
    atomic: bool = True


class PublishBody(Model):
    scope: ScopeRef = Field(default_factory=ScopeRef)
    to: ScopeKind


class CorrectionBody(Model):
    scope: ScopeRef = Field(default_factory=ScopeRef)
    correction: CorrectionInput


class RetractionBody(Model):
    scope: ScopeRef = Field(default_factory=ScopeRef)
    retraction: RetractionInput = Field(default_factory=RetractionInput)


class SearchBody(SearchRequest):
    scope: ScopeRef = Field(default_factory=ScopeRef)


class ContextBody(ContextRequest):
    scope: ScopeRef = Field(default_factory=ScopeRef)


@router.post("/episodes", response_model=WriteResult)
def ingest_episode(
    body: EpisodeBody, services: ServicesDep, project: ProjectDep, ctx: WriteContextDep, response: Response
) -> WriteResult:
    return run_once(
        services, ctx, response, WriteResult, lambda ctx: services.ingest.ingest(project, body.scope, body.episode, ctx)
    )


@router.get("/episodes", response_model=list[EpisodeView])
def episodes(
    services: ServicesDep,
    project: ProjectDep,
    scope: ScopeQueryDep,
    run_id: str | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[EpisodeView]:
    with services.runtime.db.connection(project.id) as conn:
        visible = visible_scope_ids(conn, resolve_scope(conn, project, scope, create=False))
        result = list_episodes(conn, visible, run_id, limit, offset)
        conn.rollback()
    return result


@router.get("/episodes/{episode_id}", response_model=EpisodeView)
def episode(episode_id: UUID, services: ServicesDep, project: ProjectDep, scope: ScopeQueryDep) -> EpisodeView:
    with services.runtime.db.connection(project.id) as conn:
        visible = visible_scope_ids(conn, resolve_scope(conn, project, scope, create=False))
        result = get_episode(conn, episode_id, visible)
        conn.rollback()
    return result


@router.post("/facts", response_model=WriteResult)
def remember(
    body: FactBody, services: ServicesDep, project: ProjectDep, ctx: WriteContextDep, response: Response
) -> WriteResult:
    return run_once(
        services, ctx, response, WriteResult, lambda ctx: services.writes.remember(project, body.scope, body.fact, ctx)
    )


@router.post("/facts/batch", response_model=BatchResult)
def remember_batch(
    body: BatchBody, services: ServicesDep, project: ProjectDep, ctx: WriteContextDep, response: Response
) -> BatchResult:
    return run_once(
        services,
        ctx,
        response,
        BatchResult,
        lambda ctx: services.writes.remember_many(project, body.scope, body.facts, ctx, atomic=body.atomic),
    )


@router.get("/facts", response_model=list[FactView])
def facts(
    services: ServicesDep,
    project: ProjectDep,
    scope: ScopeQueryDep,
    as_of: datetime | None = None,
    known_at: datetime | None = None,
    include_history: bool = False,
    entity_id: UUID | None = None,
    predicate: str | None = None,
    status: Annotated[list[FactStatus] | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 200,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[FactView]:
    time = TimeFilter(
        as_of=ensure_aware(as_of) if as_of else None,
        known_at=ensure_aware(known_at) if known_at else None,
        include_history=include_history,
    )
    with services.runtime.db.connection(project.id) as conn:
        visible = visible_scope_ids(conn, resolve_scope(conn, project, scope, create=False))
        result = fact_store.query_facts(
            conn,
            visible,
            time,
            entity_id=entity_id,
            predicate=predicate_name(predicate) if predicate else None,
            statuses=status,
            limit=limit,
            offset=offset,
        )
        conn.rollback()
    return result


@router.get("/facts/{fact_id}", response_model=FactView)
def fact(fact_id: UUID, services: ServicesDep, project: ProjectDep, scope: ScopeQueryDep) -> FactView:
    with services.runtime.db.connection(project.id) as conn:
        visible = visible_scope_ids(conn, resolve_scope(conn, project, scope, create=False))
        result = fact_store.get_fact(conn, fact_id, visible)
        conn.rollback()
    return result


@router.post("/facts/{fact_id}/correct", response_model=WriteResult)
def correct(
    fact_id: UUID,
    body: CorrectionBody,
    services: ServicesDep,
    project: ProjectDep,
    ctx: WriteContextDep,
    response: Response,
) -> WriteResult:
    return run_once(
        services,
        ctx,
        response,
        WriteResult,
        lambda ctx: services.writes.correct(project, body.scope, fact_id, body.correction, ctx),
    )


@router.post("/facts/{fact_id}/publish", response_model=WriteResult)
def publish(
    fact_id: UUID,
    body: PublishBody,
    services: ServicesDep,
    project: ProjectDep,
    ctx: WriteContextDep,
    response: Response,
) -> WriteResult:
    return run_once(
        services,
        ctx,
        response,
        WriteResult,
        lambda ctx: services.writes.publish(project, body.scope, fact_id, body.to, ctx),
    )


@router.post("/facts/{fact_id}/retract", response_model=WriteResult)
def retract(
    fact_id: UUID,
    body: RetractionBody,
    services: ServicesDep,
    project: ProjectDep,
    ctx: WriteContextDep,
    response: Response,
) -> WriteResult:
    return run_once(
        services,
        ctx,
        response,
        WriteResult,
        lambda ctx: services.writes.retract(project, body.scope, fact_id, body.retraction, ctx),
    )


@router.post("/search", response_model=SearchResponse)
def search(body: SearchBody, services: ServicesDep, project: ProjectDep, ctx: ContextDep) -> SearchResponse:
    request = SearchRequest(query=body.query, time=body.time, k=body.k, filters=body.filters)
    return services.reads.search(project, body.scope, request, ctx)


@router.post("/context", response_model=ContextResponse)
def context(body: ContextBody, services: ServicesDep, project: ProjectDep, ctx: ContextDep) -> ContextResponse:
    request = ContextRequest(
        query=body.query, time=body.time, token_budget=body.token_budget, k=body.k, filters=body.filters
    )
    return services.reads.context(project, body.scope, request, ctx)
