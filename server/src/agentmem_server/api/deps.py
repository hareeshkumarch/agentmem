from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Annotated

from fastapi import Depends, Header, Query, Request
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError

from agentmem_server.domain.errors import AuthenticationError, RateLimitedError, ValidationFailedError
from agentmem_server.domain.models import Model, ScopeRef, TimeFilter
from agentmem_server.services.browse import BrowseService
from agentmem_server.services.changes import ChangeService
from agentmem_server.services.entities import EntityService
from agentmem_server.services.erasure import EraseService
from agentmem_server.services.expiry import ExpiryService
from agentmem_server.services.ingest import IngestService
from agentmem_server.services.inspection import InspectService
from agentmem_server.services.jobs import JobService
from agentmem_server.services.policy import PolicyService
from agentmem_server.services.predicates import PredicateService
from agentmem_server.services.reads import ReadService
from agentmem_server.services.runtime import Runtime
from agentmem_server.services.writes import WriteService
from agentmem_server.store.keys import project_for_key
from agentmem_server.store.log import WriteContext
from agentmem_server.store.rate_limits import Bucket, take
from agentmem_server.store.scopes import Project


class Services:
    def __init__(self, runtime: Runtime) -> None:
        self.runtime = runtime
        self.writes = WriteService(runtime)
        self.reads = ReadService(runtime)
        self.ingest = IngestService(runtime)
        self.erase = EraseService(runtime)
        self.inspect = InspectService(runtime)
        self.entities = EntityService(runtime)
        self.jobs = JobService(runtime)
        self.changes = ChangeService(runtime)
        self.policy = PolicyService(runtime)
        self.predicates = PredicateService(runtime)
        self.browse = BrowseService(runtime)
        self.expiry = ExpiryService(runtime)


def get_services(request: Request) -> Services:
    services: Services = request.app.state.services
    return services


ServicesDep = Annotated[Services, Depends(get_services)]


def get_project(services: ServicesDep, authorization: Annotated[str | None, Header()] = None) -> Project:
    if authorization is None:
        raise AuthenticationError("missing Authorization header")
    scheme, _, token = authorization.partition(" ")
    if scheme.casefold() != "bearer" or not token.strip():
        raise AuthenticationError("use 'Authorization: Bearer <api key>'")
    limits = services.runtime.settings.rate_limit
    with services.runtime.db.connection(system=True) as conn:
        project = project_for_key(conn, token.strip())
        wait = (
            take(conn, project.id, Bucket(per_second=limits.requests_per_minute / 60, burst=limits.burst))
            if limits.requests_per_minute > 0
            else None
        )
        conn.commit()
    if wait is not None:
        raise RateLimitedError(wait)
    return project


ProjectDep = Annotated[Project, Depends(get_project)]


MAX_STEP = 2**31 - 1
MAX_OFFSET = 2**31 - 1
MAX_HEADER_TEXT = 200


def _header_text(name: str, value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    clean = value.strip()
    if len(clean) > MAX_HEADER_TEXT:
        raise ValidationFailedError(f"{name} can hold at most {MAX_HEADER_TEXT} characters")
    if "\x00" in clean:
        raise ValidationFailedError(f"{name} cannot contain NUL characters")
    return clean


def _step(value: str | None) -> int | None:
    if value is None:
        return None
    digits = value.strip()
    if not digits or not digits.isascii() or not digits.isdigit():
        raise ValidationFailedError("X-Agentmem-Step must be a whole number from 0 up")
    step = int(digits)
    if step > MAX_STEP:
        raise ValidationFailedError(f"X-Agentmem-Step can be at most {MAX_STEP}")
    return step


def get_context(
    x_agentmem_run: Annotated[str | None, Header()] = None,
    x_agentmem_step: Annotated[str | None, Header()] = None,
    x_agentmem_actor: Annotated[str | None, Header()] = None,
    x_agentmem_parent_run: Annotated[str | None, Header()] = None,
) -> WriteContext:
    step = _step(x_agentmem_step)
    run = _header_text("X-Agentmem-Run", x_agentmem_run)
    actor = _header_text("X-Agentmem-Actor", x_agentmem_actor) or "api"
    parent = _header_text("X-Agentmem-Parent-Run", x_agentmem_parent_run)
    if parent is not None and run is None:
        raise ValidationFailedError("a parent run needs a run id too")
    if parent is not None and parent == run:
        raise ValidationFailedError("a run cannot be its own parent")
    return WriteContext(actor=actor, run_id=run, step=step, parent_run_id=parent)


ContextDep = Annotated[WriteContext, Depends(get_context)]


def _query_model[T: Model](build: Callable[[], T]) -> T:
    try:
        return build()
    except ValidationError as exc:
        raise RequestValidationError(
            [{**error, "loc": ("query", *error["loc"])} for error in exc.errors(include_url=False)]
        ) from exc


def get_scope_query(
    user: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
    agent: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
    session: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
) -> ScopeRef:
    return _query_model(lambda: ScopeRef(user=user, agent=agent, session=session))


ScopeQueryDep = Annotated[ScopeRef, Depends(get_scope_query)]


def get_time_query(
    as_of: datetime | None = None, known_at: datetime | None = None, include_history: bool = False
) -> TimeFilter:
    return _query_model(lambda: TimeFilter(as_of=as_of, known_at=known_at, include_history=include_history))


TimeQueryDep = Annotated[TimeFilter, Depends(get_time_query)]
