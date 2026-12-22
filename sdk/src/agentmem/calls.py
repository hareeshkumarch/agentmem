from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any
from urllib.parse import quote
from uuid import UUID

from pydantic import BaseModel

from agentmem import models
from agentmem.errors import AmbiguousEntityError

Value = str | float | bool
ENTITY_LOOKUP_LIMIT = 1000


@dataclass(frozen=True)
class Scope:
    user: str | None = None
    agent: str | None = None
    session: str | None = None

    def __post_init__(self) -> None:
        for key, value in self.parts():
            if value is not None and not value.strip():
                raise ValueError(f"{key} cannot be blank; leave it out instead")

    def parts(self) -> tuple[tuple[str, str | None], ...]:
        return (("user", self.user), ("agent", self.agent), ("session", self.session))

    def body(self) -> dict[str, str]:
        return {key: value for key, value in self.parts() if value is not None}


@dataclass(frozen=True)
class Call:
    method: str
    path: str
    model: type[BaseModel] | None
    many: bool = False
    json: Mapping[str, Any] | None = None
    params: Mapping[str, Any] = field(default_factory=dict)


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        raise ValueError("datetimes sent to agentmem need a timezone")
    return value.isoformat()


def jsonable(value: Any) -> Any:
    if isinstance(value, datetime):
        return _iso(value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Mapping):
        return {str(key): jsonable(item) for key, item in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        return [jsonable(item) for item in value]
    return value


def correction_body(
    entity: str | None,
    entity_id: UUID | None,
    value: Value | None,
    value_type: str | None,
    statement: str | None,
    valid_from: datetime | None,
    source_text: str | None,
) -> dict[str, Any]:
    body: dict[str, Any] = {"object": object_body(entity, entity_id, value, value_type, None)}
    for key, item in (("statement", statement), ("source_text", source_text), ("valid_from", _iso(valid_from))):
        if item is not None:
            body[key] = item
    return body


def _time(as_of: datetime | None, known_at: datetime | None, include_history: bool) -> dict[str, Any]:
    return {"as_of": _iso(as_of), "known_at": _iso(known_at), "include_history": include_history}


def object_body(
    entity: str | None, entity_id: UUID | None, value: Value | None, value_type: str | None, entity_type: str | None
) -> dict[str, Any]:
    given = [entity is not None, entity_id is not None, value is not None]
    if sum(given) != 1:
        raise ValueError("pass exactly one of entity, entity_id or value")
    body: dict[str, Any] = {}
    if entity is not None:
        body["entity"] = entity
    if entity_id is not None:
        body["entity_id"] = str(entity_id)
    if value is not None:
        body["value"] = value
    if value_type is not None:
        body["value_type"] = value_type
    if entity_type is not None:
        body["entity_type"] = entity_type
    return body


def ingest(
    scope: Scope,
    text: str,
    kind: str,
    author: str | None,
    occurred_at: datetime | None,
    metadata: Mapping[str, Any] | None,
    extract: bool,
    allow_erased: bool = False,
) -> Call:
    episode = {
        "kind": kind,
        "content": text,
        "author": author,
        "occurred_at": _iso(occurred_at),
        "metadata": jsonable(dict(metadata or {})),
        "extract": extract,
        "allow_erased": allow_erased,
    }
    return Call("POST", "/v1/episodes", models.WriteResult, json={"scope": scope.body(), "episode": episode})


def ingest_later(
    scope: Scope,
    text: str,
    kind: str,
    author: str | None,
    occurred_at: datetime | None,
    metadata: Mapping[str, Any] | None,
    extract: bool,
    allow_erased: bool = False,
) -> Call:
    queued = ingest(scope, text, kind, author, occurred_at, metadata, extract, allow_erased)
    return Call("POST", "/v1/episodes/async", models.Job, json=queued.json)


def job(job_id: UUID) -> Call:
    return Call("GET", f"/v1/jobs/{job_id}", models.Job)


def jobs(status: str | None, run_id: str | None, limit: int) -> Call:
    params: dict[str, Any] = {"limit": limit}
    if status is not None:
        params["status"] = status
    if run_id is not None:
        params["run_id"] = run_id
    return Call("GET", "/v1/jobs", models.Job, many=True, params=params)


def cancel_job(job_id: UUID) -> Call:
    return Call("POST", f"/v1/jobs/{job_id}/cancel", models.Job)


def retry_job(job_id: UUID) -> Call:
    return Call("POST", f"/v1/jobs/{job_id}/retry", models.Job)


def runs(parent_run_id: str | None, limit: int) -> Call:
    params: dict[str, Any] = {"limit": limit}
    if parent_run_id is not None:
        params["parent"] = parent_run_id
    return Call("GET", "/v1/runs", models.RunSummary, many=True, params=params)


def publish(scope: Scope, fact_id: UUID, to: str) -> Call:
    return Call("POST", f"/v1/facts/{fact_id}/publish", models.WriteResult, json={"scope": scope.body(), "to": to})


def policy() -> Call:
    return Call("GET", "/v1/policy", models.Policy)


def set_policy(body: Mapping[str, Any]) -> Call:
    return Call("PUT", "/v1/policy", models.Policy, json=dict(body))


def project() -> Call:
    return Call("GET", "/v1/project", models.ProjectInfo)


def memory_version() -> Call:
    return Call("GET", "/v1/version", models.Version)


def changes(scope: Scope, since: str | None, limit: int) -> Call:
    params: dict[str, Any] = {**scope.body(), "limit": limit}
    if since is not None:
        params["since"] = since
    return Call("GET", "/v1/changes", models.ChangePage, params=params)


def remember_facts(scope: Scope, facts: Sequence[Mapping[str, Any]], atomic: bool) -> Call:
    return Call(
        "POST",
        "/v1/facts/batch",
        models.BatchResult,
        json={"scope": scope.body(), "facts": [jsonable(dict(fact)) for fact in facts], "atomic": atomic},
    )


def remember_fact(scope: Scope, fact: Mapping[str, Any]) -> Call:
    return Call("POST", "/v1/facts", models.WriteResult, json={"scope": scope.body(), "fact": dict(fact)})


def correct(scope: Scope, fact_id: UUID, correction: Mapping[str, Any]) -> Call:
    return Call(
        "POST",
        f"/v1/facts/{fact_id}/correct",
        models.WriteResult,
        json={"scope": scope.body(), "correction": dict(correction)},
    )


def retract(scope: Scope, fact_id: UUID, reason: str, source_text: str | None) -> Call:
    retraction: dict[str, Any] = {"reason": reason}
    if source_text is not None:
        retraction["source_text"] = source_text
    return Call(
        "POST",
        f"/v1/facts/{fact_id}/retract",
        models.WriteResult,
        json={"scope": scope.body(), "retraction": retraction},
    )


@dataclass(frozen=True)
class Filters:
    predicates: Sequence[str] | None = None
    entity_ids: Sequence[UUID] | None = None
    statuses: Sequence[str] | None = None

    def body(self) -> dict[str, Any] | None:
        body: dict[str, Any] = {}
        if self.predicates:
            body["predicates"] = list(self.predicates)
        if self.entity_ids:
            body["entity_ids"] = [str(item) for item in self.entity_ids]
        if self.statuses:
            body["statuses"] = list(self.statuses)
        return body or None


def search(
    scope: Scope,
    query: str,
    as_of: datetime | None,
    known_at: datetime | None,
    include_history: bool,
    k: int | None,
    filters: Filters | None = None,
) -> Call:
    return Call(
        "POST",
        "/v1/search",
        models.SearchResult,
        json={
            "scope": scope.body(),
            "query": query,
            "time": _time(as_of, known_at, include_history),
            "k": k,
            "filters": filters.body() if filters else None,
        },
    )


def context(
    scope: Scope,
    query: str,
    token_budget: int,
    as_of: datetime | None,
    known_at: datetime | None,
    k: int | None,
    filters: Filters | None = None,
) -> Call:
    return Call(
        "POST",
        "/v1/context",
        models.ContextResult,
        json={
            "scope": scope.body(),
            "query": query,
            "token_budget": token_budget,
            "time": _time(as_of, known_at, False),
            "k": k,
            "filters": filters.body() if filters else None,
        },
    )


def facts(
    scope: Scope,
    as_of: datetime | None,
    known_at: datetime | None,
    include_history: bool,
    entity_id: UUID | None,
    predicate: str | None,
    limit: int,
    offset: int,
) -> Call:
    params: dict[str, Any] = {**scope.body(), "include_history": include_history, "limit": limit, "offset": offset}
    for key, value in (
        ("as_of", _iso(as_of)),
        ("known_at", _iso(known_at)),
        ("predicate", predicate),
        ("entity_id", str(entity_id) if entity_id else None),
    ):
        if value is not None:
            params[key] = value
    return Call("GET", "/v1/facts", models.Fact, many=True, params=params)


def entities(scope: Scope, query: str | None, limit: int) -> Call:
    params: dict[str, Any] = {**scope.body(), "limit": limit}
    if query is not None:
        params["q"] = query
    return Call("GET", "/v1/entities", models.Entity, many=True, params=params)


def erase(scope: Scope, target: str, ids: Mapping[str, Any], reason: str, preview: bool) -> Call:
    body = {
        "scope": scope.body(),
        "target": target,
        "reason": reason,
        **{k: v for k, v in ids.items() if v is not None},
    }
    if preview:
        return Call("POST", "/v1/erase/preview", models.ErasePreview, json=body)
    return Call("POST", "/v1/erase", models.EraseReport, json=body)


def history(scope: Scope, fact_id: UUID) -> Call:
    return Call("GET", f"/v1/facts/{fact_id}/history", models.FactHistory, params=scope.body())


def timeline(scope: Scope, entity_id: UUID) -> Call:
    return Call("GET", f"/v1/entities/{entity_id}/timeline", models.EntityTimeline, params=scope.body())


def step(run_id: str, number: int) -> Call:
    return Call("GET", f"/v1/runs/{quote(run_id, safe='')}/steps/{number}", models.StepView)


def operations(run_id: str | None, limit: int) -> Call:
    params: dict[str, Any] = {"limit": limit}
    if run_id is not None:
        params["run_id"] = run_id
    return Call("GET", "/v1/operations", models.Operation, many=True, params=params)


def register_predicate(name: str, cardinality: str, ttl_seconds: float | None, description: str) -> Call:
    return Call(
        "POST",
        "/v1/predicates",
        models.Predicate,
        json={"name": name, "cardinality": cardinality, "ttl_seconds": ttl_seconds, "description": description},
    )


def pick_entity(found: list[models.Entity], name: str) -> models.Entity:
    wanted = " ".join(name.casefold().split())
    exact = [entity for entity in found if any(" ".join(a.casefold().split()) == wanted for a in entity.aliases)]
    if len(exact) == 1:
        return exact[0]
    if not exact:
        raise AmbiguousEntityError(f"no entity named {name!r} in this scope")
    raise AmbiguousEntityError(f"{len(exact)} entities are named {name!r}; pass entity_id instead")


def entity_candidates(scope: Scope, entity_id: UUID | None) -> Call:
    params: dict[str, Any] = dict(scope.body())
    if entity_id is not None:
        params["entity_id"] = str(entity_id)
    return Call("GET", "/v1/entity-candidates", models.EntityCandidate, many=True, params=params)


def merge_entities(scope: Scope, source_id: UUID, into: UUID) -> Call:
    return Call(
        "POST", f"/v1/entities/{source_id}/merge", models.MergeResult, json={"scope": scope.body(), "into": str(into)}
    )


def split_merge(operation_id: UUID) -> Call:
    return Call("POST", f"/v1/merges/{operation_id}/split", models.SplitResult, json={})


def entity_profile(
    scope: Scope, entity_id: UUID, as_of: datetime | None, known_at: datetime | None, limit: int
) -> Call:
    params: dict[str, Any] = {**scope.body(), "limit": limit}
    for key, value in (("as_of", as_of), ("known_at", known_at)):
        if value is not None:
            params[key] = _iso(value)
    return Call("GET", f"/v1/entities/{entity_id}/profile", models.EntityProfile, params=params)


def edit_entity(scope: Scope, entity_id: UUID, name: str | None, entity_type: str | None) -> Call:
    body: dict[str, Any] = {"scope": scope.body()}
    if name is not None:
        body["name"] = name
    if entity_type is not None:
        body["type"] = entity_type
    return Call("PATCH", f"/v1/entities/{entity_id}", models.EntityChange, json=body)


def add_alias(scope: Scope, entity_id: UUID, alias: str) -> Call:
    return Call(
        "POST", f"/v1/entities/{entity_id}/aliases", models.EntityChange, json={"scope": scope.body(), "alias": alias}
    )


def remove_alias(scope: Scope, entity_id: UUID, alias: str) -> Call:
    return Call(
        "DELETE",
        f"/v1/entities/{entity_id}/aliases/{quote(alias, safe='')}",
        models.EntityChange,
        params=dict(scope.body()),
    )


def keep_apart(scope: Scope, entity_id: UUID, candidate_id: UUID) -> Call:
    return Call(
        "POST",
        "/v1/entity-candidates/keep-apart",
        models.DistinctResult,
        json={"scope": scope.body(), "entity_id": str(entity_id), "candidate_id": str(candidate_id)},
    )
