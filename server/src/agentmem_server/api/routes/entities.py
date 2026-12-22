from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Path, Query, Response

from agentmem_server.api.deps import MAX_OFFSET, ProjectDep, ScopeQueryDep, ServicesDep, TimeQueryDep
from agentmem_server.api.errors import ERROR_RESPONSES
from agentmem_server.api.idempotency import WriteContextDep, run_once
from agentmem_server.api.schemas import MergeBody
from agentmem_server.domain.entities import (
    AliasEdit,
    DistinctPair,
    DistinctResult,
    EntityCandidate,
    EntityChange,
    EntityEdit,
    EntityProfile,
    MergeResult,
    SplitResult,
)
from agentmem_server.domain.inspection import EntityTimeline
from agentmem_server.domain.models import EntityView, NulFree

router = APIRouter(prefix="/v1", responses=ERROR_RESPONSES)


@router.get("/entities", response_model=list[EntityView])
def entities(
    services: ServicesDep,
    project: ProjectDep,
    scope: ScopeQueryDep,
    q: NulFree | None = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 200,
    offset: Annotated[int, Query(ge=0, le=MAX_OFFSET)] = 0,
) -> list[EntityView]:
    return services.browse.entities(project, scope, q, limit, offset)


@router.get("/entities/{entity_id}/timeline", response_model=EntityTimeline)
def timeline(entity_id: UUID, services: ServicesDep, project: ProjectDep, scope: ScopeQueryDep) -> EntityTimeline:
    return services.inspect.entity_timeline(project, scope, entity_id)


@router.get("/entity-candidates", response_model=list[EntityCandidate])
def entity_candidates(
    services: ServicesDep, project: ProjectDep, scope: ScopeQueryDep, entity_id: UUID | None = None
) -> list[EntityCandidate]:
    return services.entities.candidates(project, scope, entity_id)


@router.post("/entities/{entity_id}/merge", response_model=MergeResult)
def merge_entity(
    entity_id: UUID,
    body: MergeBody,
    services: ServicesDep,
    project: ProjectDep,
    ctx: WriteContextDep,
    response: Response,
) -> MergeResult:
    return run_once(
        services,
        ctx,
        response,
        MergeResult,
        lambda ctx: services.entities.merge(project, body.scope, entity_id, body.into, ctx),
    )


@router.post("/merges/{operation_id}/split", response_model=SplitResult)
def split_merge(
    operation_id: UUID, services: ServicesDep, project: ProjectDep, ctx: WriteContextDep, response: Response
) -> SplitResult:
    return run_once(
        services, ctx, response, SplitResult, lambda ctx: services.entities.split(project, operation_id, ctx)
    )


@router.get("/entities/{entity_id}/profile", response_model=EntityProfile)
def profile(
    entity_id: UUID,
    services: ServicesDep,
    project: ProjectDep,
    scope: ScopeQueryDep,
    time: TimeQueryDep,
    limit: Annotated[int, Query(ge=1, le=1000)] = 200,
) -> EntityProfile:
    return services.entities.profile(project, scope, entity_id, time, limit)


@router.patch("/entities/{entity_id}", response_model=EntityChange)
def edit_entity(
    entity_id: UUID,
    body: EntityEdit,
    services: ServicesDep,
    project: ProjectDep,
    ctx: WriteContextDep,
    response: Response,
) -> EntityChange:
    return run_once(
        services, ctx, response, EntityChange, lambda ctx: services.entities.edit(project, entity_id, body, ctx)
    )


@router.post("/entities/{entity_id}/aliases", response_model=EntityChange)
def add_alias(
    entity_id: UUID,
    body: AliasEdit,
    services: ServicesDep,
    project: ProjectDep,
    ctx: WriteContextDep,
    response: Response,
) -> EntityChange:
    return run_once(
        services, ctx, response, EntityChange, lambda ctx: services.entities.add_alias(project, entity_id, body, ctx)
    )


@router.delete("/entities/{entity_id}/aliases/{alias:path}", response_model=EntityChange)
def remove_alias(
    entity_id: UUID,
    alias: Annotated[NulFree, Path(max_length=500)],
    services: ServicesDep,
    project: ProjectDep,
    scope: ScopeQueryDep,
    ctx: WriteContextDep,
    response: Response,
) -> EntityChange:
    body = AliasEdit(scope=scope, alias=alias)
    return run_once(
        services, ctx, response, EntityChange, lambda ctx: services.entities.remove_alias(project, entity_id, body, ctx)
    )


@router.post("/entity-candidates/keep-apart", response_model=DistinctResult)
def keep_apart(
    body: DistinctPair, services: ServicesDep, project: ProjectDep, ctx: WriteContextDep, response: Response
) -> DistinctResult:
    return run_once(
        services, ctx, response, DistinctResult, lambda ctx: services.entities.keep_apart(project, body, ctx)
    )
