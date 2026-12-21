from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Response
from pydantic import Field

from agentmem_server.api.deps import ContextDep, ProjectDep, ScopeQueryDep, ServicesDep
from agentmem_server.api.errors import ERROR_RESPONSES
from agentmem_server.api.idempotency import WriteContextDep, run_once
from agentmem_server.domain.entities import MergeResult, SplitResult
from agentmem_server.domain.erasure import ErasePreview, EraseReport, EraseRequest
from agentmem_server.domain.inputs import PredicateInput, PredicatePatch
from agentmem_server.domain.models import Model, PredicateView, ScopeRef
from agentmem_server.domain.policy import AdmissionPolicy, PolicyView
from agentmem_server.services.expiry import sweep_expired
from agentmem_server.store.idempotency import purge_expired
from agentmem_server.store.predicates import list_predicates
from agentmem_server.store.scopes import resolve_scope, subtree_scope_ids

router = APIRouter(prefix="/v1", responses=ERROR_RESPONSES)


class EraseBody(EraseRequest):
    scope: ScopeRef = Field(default_factory=ScopeRef)


class ProjectInfo(Model):
    id: UUID
    name: str
    embedding_model: str
    extraction: str | None
    token_counter: str


class ExpiryResult(Model):
    expired_fact_ids: list[UUID]
    purged_idempotency_keys: int


def _erase_request(body: EraseBody) -> EraseRequest:
    return EraseRequest.model_validate(body.model_dump(exclude={"scope"}))


@router.get("/project", response_model=ProjectInfo)
def project_info(services: ServicesDep, project: ProjectDep) -> ProjectInfo:
    runtime = services.runtime
    return ProjectInfo(
        id=project.id,
        name=project.name,
        embedding_model=runtime.embedder.model_id,
        extraction=runtime.extractor.version if runtime.extractor is not None else None,
        token_counter=runtime.counter.name,
    )


@router.get("/predicates", response_model=list[PredicateView])
def predicates(services: ServicesDep, project: ProjectDep) -> list[PredicateView]:
    with services.runtime.db.connection(project.id) as conn:
        result = list_predicates(conn, project.id)
        conn.rollback()
    return result


@router.post("/predicates", response_model=PredicateView)
def register(
    body: PredicateInput, services: ServicesDep, project: ProjectDep, ctx: WriteContextDep, response: Response
) -> PredicateView:
    return run_once(
        services, ctx, response, PredicateView, lambda ctx: services.writes.register_predicate(project, body, ctx)
    )


@router.patch("/predicates/{name}", response_model=PredicateView)
def update(
    name: str,
    body: PredicatePatch,
    services: ServicesDep,
    project: ProjectDep,
    ctx: WriteContextDep,
    response: Response,
) -> PredicateView:
    return run_once(
        services, ctx, response, PredicateView, lambda ctx: services.writes.update_predicate(project, name, body, ctx)
    )


@router.post("/erase/preview", response_model=ErasePreview)
def erase_preview(body: EraseBody, services: ServicesDep, project: ProjectDep) -> ErasePreview:
    return services.erase.preview(project, body.scope, _erase_request(body))


@router.post("/erase", response_model=EraseReport)
def erase(
    body: EraseBody, services: ServicesDep, project: ProjectDep, ctx: WriteContextDep, response: Response
) -> EraseReport:
    return run_once(
        services,
        ctx,
        response,
        EraseReport,
        lambda ctx: services.erase.erase(project, body.scope, _erase_request(body), ctx),
    )


@router.get("/erasures/{erasure_id}", response_model=EraseReport)
def erasure(erasure_id: UUID, services: ServicesDep, project: ProjectDep) -> EraseReport:
    return services.erase.get_report(project, erasure_id)


@router.post("/maintenance/expire", response_model=ExpiryResult)
def expire(services: ServicesDep, project: ProjectDep, scope: ScopeQueryDep, ctx: ContextDep) -> ExpiryResult:
    with services.runtime.db.transaction(project.id) as conn:
        scope_ids = subtree_scope_ids(conn, resolve_scope(conn, project, scope, create=False))
        expired = sweep_expired(conn, project.id, scope_ids, ctx)
        purged = purge_expired(conn, project.id, services.runtime.settings.idempotency_retention_hours)
    return ExpiryResult(expired_fact_ids=expired, purged_idempotency_keys=purged)


class MergeBody(Model):
    scope: ScopeRef = Field(default_factory=ScopeRef)
    into: UUID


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


@router.get("/policy", response_model=PolicyView)
def policy(services: ServicesDep, project: ProjectDep) -> PolicyView:
    return services.policy.current(project)


@router.put("/policy", response_model=PolicyView)
def save_policy(
    body: AdmissionPolicy, services: ServicesDep, project: ProjectDep, ctx: WriteContextDep, response: Response
) -> PolicyView:
    return run_once(services, ctx, response, PolicyView, lambda ctx: services.policy.save(project, body, ctx))


@router.get("/policy/versions", response_model=list[PolicyView])
def policy_history(
    services: ServicesDep, project: ProjectDep, limit: Annotated[int, Query(ge=1, le=200)] = 50
) -> list[PolicyView]:
    return services.policy.versions(project, limit)
