from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Path, Query

from agentmem_server.api.deps import ProjectDep, ScopeQueryDep, ServicesDep
from agentmem_server.api.errors import ERROR_RESPONSES
from agentmem_server.domain.enums import OperationKind
from agentmem_server.domain.inspection import FactHistory, FactProvenance, RunSummary, StepView
from agentmem_server.domain.models import NulFree, OperationView, ScopeView

router = APIRouter(prefix="/v1", responses=ERROR_RESPONSES)


@router.get("/scopes", response_model=list[ScopeView])
def scopes(services: ServicesDep, project: ProjectDep) -> list[ScopeView]:
    return services.browse.scopes(project)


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
    kind: OperationKind | None = None,
    run_id: NulFree | None = None,
    rule: NulFree | None = None,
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
    parent: Annotated[NulFree | None, Query(max_length=200)] = None,
) -> list[RunSummary]:
    return services.inspect.runs(project, limit, parent)


@router.get("/runs/{run_id:path}/steps/{step}", response_model=StepView)
def run_step(
    run_id: Annotated[NulFree, Path(max_length=200)],
    step: Annotated[int, Path(ge=0, le=2**31 - 1)],
    services: ServicesDep,
    project: ProjectDep,
) -> StepView:
    return services.inspect.step(project, run_id, step)
