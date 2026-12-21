from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query

from agentmem_server.api.deps import ProjectDep, ScopeQueryDep, ServicesDep
from agentmem_server.api.errors import ERROR_RESPONSES
from agentmem_server.domain.entities import EntityCandidate
from agentmem_server.domain.inspection import EntityTimeline, FactHistory, FactProvenance, RunSummary, StepView
from agentmem_server.domain.models import EntityView, OperationView, ScopeView
from agentmem_server.store.entities import list_entities
from agentmem_server.store.scopes import list_scopes, resolve_scope, visible_scope_ids

router = APIRouter(prefix="/v1", responses=ERROR_RESPONSES)


@router.get("/scopes", response_model=list[ScopeView])
def scopes(services: ServicesDep, project: ProjectDep) -> list[ScopeView]:
    with services.runtime.db.connection(project.id) as conn:
        result = list_scopes(conn, project)
        conn.rollback()
    return result


@router.get("/entities", response_model=list[EntityView])
def entities(
    services: ServicesDep,
    project: ProjectDep,
    scope: ScopeQueryDep,
    q: str | None = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 200,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[EntityView]:
    with services.runtime.db.connection(project.id) as conn:
        visible = visible_scope_ids(conn, resolve_scope(conn, project, scope, create=False))
        result = list_entities(conn, visible, q, limit, offset)
        conn.rollback()
    return result


@router.get("/entities/{entity_id}/timeline", response_model=EntityTimeline)
def timeline(entity_id: UUID, services: ServicesDep, project: ProjectDep, scope: ScopeQueryDep) -> EntityTimeline:
    return services.inspect.entity_timeline(project, scope, entity_id)


@router.get("/facts/{fact_id}/history", response_model=FactHistory)
def history(fact_id: UUID, services: ServicesDep, project: ProjectDep, scope: ScopeQueryDep) -> FactHistory:
    return services.inspect.fact_history(project, scope, fact_id)


@router.get("/facts/{fact_id}/provenance", response_model=FactProvenance)
def provenance(fact_id: UUID, services: ServicesDep, project: ProjectDep, scope: ScopeQueryDep) -> FactProvenance:
    return services.inspect.provenance(project, scope, fact_id)


@router.get("/operations", response_model=list[OperationView])
def operations(
    services: ServicesDep,
    project: ProjectDep,
    kind: str | None = None,
    run_id: str | None = None,
    rule: str | None = None,
    fact_id: UUID | None = None,
    before_seq: int | None = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
) -> list[OperationView]:
    return services.inspect.operations(
        project,
        kind=kind,
        run_id=run_id,
        rule_prefix=rule,
        fact_id=fact_id,
        before_seq=before_seq,
        limit=limit,
    )


@router.get("/runs", response_model=list[RunSummary])
def runs(
    services: ServicesDep,
    project: ProjectDep,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    parent: Annotated[str | None, Query(max_length=200)] = None,
) -> list[RunSummary]:
    return services.inspect.runs(project, limit, parent)


@router.get("/runs/{run_id}/steps/{step}", response_model=StepView)
def run_step(run_id: str, step: int, services: ServicesDep, project: ProjectDep) -> StepView:
    return services.inspect.step(project, run_id, step)


@router.get("/entity-candidates", response_model=list[EntityCandidate])
def entity_candidates(
    services: ServicesDep, project: ProjectDep, scope: ScopeQueryDep, entity_id: UUID | None = None
) -> list[EntityCandidate]:
    return services.entities.candidates(project, scope, entity_id)
