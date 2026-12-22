from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Response

from agentmem_server.api.deps import MAX_OFFSET, ContextDep, ProjectDep, ScopeQueryDep, ServicesDep, TimeQueryDep
from agentmem_server.api.errors import ERROR_RESPONSES
from agentmem_server.api.idempotency import WriteContextDep, run_once
from agentmem_server.api.schemas import (
    BatchBody,
    ContextBody,
    CorrectionBody,
    EpisodeBody,
    FactBody,
    PublishBody,
    RetractionBody,
    SearchBody,
)
from agentmem_server.domain.enums import FactStatus
from agentmem_server.domain.models import EpisodeView, FactView, NulFree, WriteResult
from agentmem_server.domain.reads import ContextRequest, ContextResponse, SearchRequest, SearchResponse
from agentmem_server.domain.writes import BatchResult

router = APIRouter(prefix="/v1", responses=ERROR_RESPONSES)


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
    run_id: NulFree | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    offset: Annotated[int, Query(ge=0, le=MAX_OFFSET)] = 0,
) -> list[EpisodeView]:
    return services.browse.episodes(project, scope, run_id, limit, offset)


@router.get("/episodes/{episode_id}", response_model=EpisodeView)
def episode(episode_id: UUID, services: ServicesDep, project: ProjectDep, scope: ScopeQueryDep) -> EpisodeView:
    return services.browse.episode(project, scope, episode_id)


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
    time: TimeQueryDep,
    entity_id: UUID | None = None,
    predicate: NulFree | None = None,
    status: Annotated[list[FactStatus] | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 200,
    offset: Annotated[int, Query(ge=0, le=MAX_OFFSET)] = 0,
) -> list[FactView]:
    return services.browse.facts(
        project,
        scope,
        time,
        entity_id=entity_id,
        predicate=predicate,
        statuses=status,
        limit=limit,
        offset=offset,
    )


@router.get("/facts/{fact_id}", response_model=FactView)
def fact(fact_id: UUID, services: ServicesDep, project: ProjectDep, scope: ScopeQueryDep) -> FactView:
    return services.browse.fact(project, scope, fact_id)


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
