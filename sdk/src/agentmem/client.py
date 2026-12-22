from __future__ import annotations

import itertools
import time
import uuid
from abc import ABC, abstractmethod
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime
from importlib.metadata import version
from typing import Any
from uuid import UUID

import httpx

from agentmem import calls, models
from agentmem.calls import Call, Filters, Scope, Value
from agentmem.errors import AgentMemError
from agentmem.retry import RetryPolicy, idempotency_headers

DEFAULT_URL = "http://localhost:8000"
USER_AGENT = f"agentmem-store/{version('agentmem-store')}"


def _headers(api_key: str | None, actor: str | None) -> dict[str, str]:
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if actor:
        headers["X-Agentmem-Actor"] = _header_text("actor", actor)
    return headers


def _header_text(name: str, value: str) -> str:
    if not value.isascii() or not value.isprintable():
        raise ValueError(f"{name} {value!r} must use printable ASCII characters, because it travels in an HTTP header")
    return value


def _run_headers(run_id: str | None, step: int | None, parent_run_id: str | None = None) -> dict[str, str]:
    headers: dict[str, str] = {}
    if run_id is not None:
        headers["X-Agentmem-Run"] = _header_text("run id", run_id)
    if parent_run_id is not None:
        headers["X-Agentmem-Parent-Run"] = _header_text("parent run id", parent_run_id)
    if step is not None:
        headers["X-Agentmem-Step"] = str(step)
    return headers


def error_info(response: httpx.Response) -> dict[str, Any]:
    try:
        body = response.json()
    except ValueError:
        return {}
    error = body.get("error") if isinstance(body, dict) else None
    return error if isinstance(error, dict) else {}


def _decode(call: Call, response: httpx.Response) -> Any:
    if response.status_code >= 400:
        error = error_info(response)
        details = error.get("details")
        retryable = error.get("retryable")
        raise AgentMemError(
            response.status_code,
            str(error.get("code") or "http_error"),
            str(error.get("message") or response.text or response.reason_phrase),
            details if isinstance(details, list) else None,
            retryable if isinstance(retryable, bool) else None,
        )
    try:
        payload = response.json()
    except ValueError as exc:
        raise AgentMemError(
            response.status_code, "invalid_response", "the server's response is not JSON; check the URL"
        ) from exc
    if call.model is None:
        return payload
    if call.many:
        return [call.model.model_validate(item) for item in payload]
    return call.model.model_validate(payload)


def _fact_body(
    subject: str | None,
    subject_id: UUID | None,
    predicate: str,
    entity: str | None,
    entity_id: UUID | None,
    value: Value | None,
    value_type: str | None,
    entity_type: str | None,
    options: Mapping[str, Any],
) -> dict[str, Any]:
    body: dict[str, Any] = {"predicate": predicate}
    if subject is not None:
        body["subject"] = subject
    if subject_id is not None:
        body["subject_id"] = str(subject_id)
    if not options.get("negate") or any(item is not None for item in (entity, entity_id, value)):
        body["object"] = calls.object_body(entity, entity_id, value, value_type, entity_type)
    for key, item in options.items():
        if item is None:
            continue
        body[key] = calls.jsonable(item)
    return body


class _Operations(ABC):
    _scope: Scope

    @abstractmethod
    def _execute(self, call: Call) -> Any: ...

    def remember(
        self,
        text: str,
        *,
        kind: str = "user_message",
        author: str | None = None,
        occurred_at: datetime | None = None,
        metadata: Mapping[str, Any] | None = None,
        extract: bool = True,
        allow_erased: bool = False,
    ) -> models.WriteResult:
        result: models.WriteResult = self._execute(
            calls.ingest(self._scope, text, kind, author, occurred_at, metadata, extract, allow_erased)
        )
        return result

    def remember_later(
        self,
        text: str,
        *,
        kind: str = "user_message",
        author: str | None = None,
        occurred_at: datetime | None = None,
        metadata: Mapping[str, Any] | None = None,
        extract: bool = True,
        allow_erased: bool = False,
    ) -> models.Job:
        result: models.Job = self._execute(
            calls.ingest_later(self._scope, text, kind, author, occurred_at, metadata, extract, allow_erased)
        )
        return result

    def job(self, job_id: UUID) -> models.Job:
        result: models.Job = self._execute(calls.job(job_id))
        return result

    def jobs(self, *, status: str | None = None, run_id: str | None = None, limit: int = 50) -> list[models.Job]:
        result: list[models.Job] = self._execute(calls.jobs(status, run_id, limit))
        return result

    def cancel_job(self, job_id: UUID) -> models.Job:
        result: models.Job = self._execute(calls.cancel_job(job_id))
        return result

    def retry_job(self, job_id: UUID) -> models.Job:
        result: models.Job = self._execute(calls.retry_job(job_id))
        return result

    def wait_for_job(self, job_id: UUID, *, timeout: float = 60.0, poll: float = 0.5) -> models.Job:
        if poll <= 0:
            raise ValueError("poll must be positive")
        deadline = time.monotonic() + timeout
        while True:
            current = self.job(job_id)
            if current.finished:
                return current
            if time.monotonic() >= deadline:
                raise TimeoutError(f"job {job_id} is still {current.status} after {timeout} seconds")
            time.sleep(poll)

    def publish(self, fact_id: UUID, *, to: str) -> models.WriteResult:
        result: models.WriteResult = self._execute(calls.publish(self._scope, fact_id, to))
        return result

    def policy(self) -> models.Policy:
        result: models.Policy = self._execute(calls.policy())
        return result

    def set_policy(self, **policy: Any) -> models.Policy:
        result: models.Policy = self._execute(calls.set_policy(policy))
        return result

    def project(self) -> models.ProjectInfo:
        result: models.ProjectInfo = self._execute(calls.project())
        return result

    def memory_version(self) -> str:
        result: models.Version = self._execute(calls.memory_version())
        return result.memory_version

    def changes(self, since: str | None = None, *, limit: int = 100) -> models.ChangePage:
        result: models.ChangePage = self._execute(calls.changes(self._scope, since, limit))
        return result

    def remember_facts(self, facts: Sequence[Mapping[str, Any]], *, atomic: bool = True) -> models.BatchResult:
        result: models.BatchResult = self._execute(calls.remember_facts(self._scope, facts, atomic))
        return result

    def remember_fact(
        self,
        subject: str | None,
        predicate: str,
        *,
        entity: str | None = None,
        entity_id: UUID | None = None,
        value: Value | None = None,
        value_type: str | None = None,
        entity_type: str | None = None,
        subject_id: UUID | None = None,
        statement: str | None = None,
        valid_from: datetime | None = None,
        cardinality: str | None = None,
        confidence: float = 1.0,
        source_kind: str = "manual",
        source_text: str | None = None,
        author: str | None = None,
        negate: bool = False,
        origin: str = "stated",
        allow_erased: bool = False,
    ) -> models.WriteResult:
        body = _fact_body(
            subject,
            subject_id,
            predicate,
            entity,
            entity_id,
            value,
            value_type,
            entity_type,
            {
                "statement": statement,
                "valid_from": valid_from,
                "cardinality": cardinality,
                "confidence": confidence,
                "source_kind": source_kind,
                "source_text": source_text,
                "author": author,
                "negate": negate,
                "origin": origin,
                "allow_erased": allow_erased,
            },
        )
        result: models.WriteResult = self._execute(calls.remember_fact(self._scope, body))
        return result

    def correct(
        self,
        fact_id: UUID,
        *,
        entity: str | None = None,
        entity_id: UUID | None = None,
        value: Value | None = None,
        value_type: str | None = None,
        statement: str | None = None,
        valid_from: datetime | None = None,
        source_text: str | None = None,
    ) -> models.WriteResult:
        body = calls.correction_body(entity, entity_id, value, value_type, statement, valid_from, source_text)
        result: models.WriteResult = self._execute(calls.correct(self._scope, fact_id, body))
        return result

    def retract(self, fact_id: UUID, *, reason: str = "", source_text: str | None = None) -> models.WriteResult:
        result: models.WriteResult = self._execute(calls.retract(self._scope, fact_id, reason, source_text))
        return result

    def search(
        self,
        query: str,
        *,
        as_of: datetime | None = None,
        known_at: datetime | None = None,
        include_history: bool = False,
        k: int | None = None,
        predicates: Sequence[str] | None = None,
        entity_ids: Sequence[UUID] | None = None,
        statuses: Sequence[str] | None = None,
    ) -> list[models.SearchHit]:
        result: models.SearchResult = self._execute(
            calls.search(
                self._scope, query, as_of, known_at, include_history, k, Filters(predicates, entity_ids, statuses)
            )
        )
        return result.hits

    def context(
        self,
        query: str,
        *,
        token_budget: int,
        as_of: datetime | None = None,
        known_at: datetime | None = None,
        k: int | None = None,
        predicates: Sequence[str] | None = None,
        entity_ids: Sequence[UUID] | None = None,
        statuses: Sequence[str] | None = None,
    ) -> models.ContextResult:
        result: models.ContextResult = self._execute(
            calls.context(
                self._scope, query, token_budget, as_of, known_at, k, Filters(predicates, entity_ids, statuses)
            )
        )
        return result

    def facts(
        self,
        *,
        as_of: datetime | None = None,
        known_at: datetime | None = None,
        include_history: bool = False,
        entity_id: UUID | None = None,
        predicate: str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[models.Fact]:
        result: list[models.Fact] = self._execute(
            calls.facts(self._scope, as_of, known_at, include_history, entity_id, predicate, limit, offset)
        )
        return result

    def entities(self, query: str | None = None, *, limit: int = 200) -> list[models.Entity]:
        result: list[models.Entity] = self._execute(calls.entities(self._scope, query, limit))
        return result

    def forget(
        self,
        *,
        fact_id: UUID | None = None,
        entity: str | None = None,
        entity_id: UUID | None = None,
        episode_id: UUID | None = None,
        text: str | None = None,
        everything: bool = False,
        reason: str = "",
    ) -> models.EraseReport:
        report: models.EraseReport = self._execute(
            self._erase_call(fact_id, entity, entity_id, episode_id, text, everything, reason, preview=False)
        )
        return report

    def preview_forget(
        self,
        *,
        fact_id: UUID | None = None,
        entity: str | None = None,
        entity_id: UUID | None = None,
        episode_id: UUID | None = None,
        text: str | None = None,
        everything: bool = False,
    ) -> models.ErasePreview:
        preview: models.ErasePreview = self._execute(
            self._erase_call(fact_id, entity, entity_id, episode_id, text, everything, "", preview=True)
        )
        return preview

    def _erase_call(
        self,
        fact_id: UUID | None,
        entity: str | None,
        entity_id: UUID | None,
        episode_id: UUID | None,
        text: str | None,
        everything: bool,
        reason: str,
        *,
        preview: bool,
    ) -> Call:
        targets = {
            "fact": fact_id,
            "entity": entity_id or entity,
            "episode": episode_id,
            "text": text,
            "scope": True if everything else None,
        }
        chosen = [name for name, item in targets.items() if item is not None]
        if len(chosen) != 1:
            raise ValueError("pass exactly one of fact_id, entity, entity_id, episode_id, text or everything=True")
        target = chosen[0]
        if target == "entity" and entity_id is None and entity is not None:
            found: list[models.Entity] = self._execute(calls.entities(self._scope, entity, calls.ENTITY_LOOKUP_LIMIT))
            entity_id = calls.pick_entity(found, entity).id
        ids = {
            "fact_id": str(fact_id) if fact_id else None,
            "entity_id": str(entity_id) if entity_id else None,
            "episode_id": str(episode_id) if episode_id else None,
            "text": text,
        }
        return calls.erase(self._scope, target, ids, reason, preview)

    def history(self, fact_id: UUID) -> models.FactHistory:
        result: models.FactHistory = self._execute(calls.history(self._scope, fact_id))
        return result

    def timeline(self, entity_id: UUID) -> models.EntityTimeline:
        result: models.EntityTimeline = self._execute(calls.timeline(self._scope, entity_id))
        return result

    def possible_duplicates(self, entity_id: UUID | None = None) -> list[models.EntityCandidate]:
        result: list[models.EntityCandidate] = self._execute(calls.entity_candidates(self._scope, entity_id))
        return result

    def merge_entities(self, source_id: UUID, *, into: UUID) -> models.MergeResult:
        result: models.MergeResult = self._execute(calls.merge_entities(self._scope, source_id, into))
        return result

    def entity_profile(
        self,
        entity_id: UUID,
        *,
        as_of: datetime | None = None,
        known_at: datetime | None = None,
        limit: int = 200,
    ) -> models.EntityProfile:
        result: models.EntityProfile = self._execute(
            calls.entity_profile(self._scope, entity_id, as_of, known_at, limit)
        )
        return result

    def edit_entity(
        self, entity_id: UUID, *, name: str | None = None, entity_type: str | None = None
    ) -> models.EntityChange:
        result: models.EntityChange = self._execute(calls.edit_entity(self._scope, entity_id, name, entity_type))
        return result

    def add_alias(self, entity_id: UUID, alias: str) -> models.EntityChange:
        result: models.EntityChange = self._execute(calls.add_alias(self._scope, entity_id, alias))
        return result

    def remove_alias(self, entity_id: UUID, alias: str) -> models.EntityChange:
        result: models.EntityChange = self._execute(calls.remove_alias(self._scope, entity_id, alias))
        return result

    def keep_apart(self, entity_id: UUID, candidate_id: UUID) -> models.DistinctResult:
        result: models.DistinctResult = self._execute(calls.keep_apart(self._scope, entity_id, candidate_id))
        return result

    def split_merge(self, merge_operation_id: UUID) -> models.SplitResult:
        result: models.SplitResult = self._execute(calls.split_merge(merge_operation_id))
        return result


class Memory(_Operations):
    def __init__(
        self,
        url: str = DEFAULT_URL,
        api_key: str | None = None,
        *,
        user: str | None = None,
        agent: str | None = None,
        session: str | None = None,
        actor: str | None = None,
        timeout: float = 120.0,
        retry: RetryPolicy | None = None,
        http_client: httpx.Client | None = None,
    ) -> None:
        self._scope = Scope(user=user, agent=agent, session=session)
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(base_url=url, timeout=timeout)
        self._headers = _headers(api_key, actor)
        self._retry = retry or RetryPolicy()

    def __enter__(self) -> Memory:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def send(
        self, call: Call, run_id: str | None = None, step: int | None = None, parent_run_id: str | None = None
    ) -> Any:
        headers = {**self._headers, **_run_headers(run_id, step, parent_run_id), **idempotency_headers(call)}
        attempt = 0
        while True:
            try:
                response = self._client.request(
                    call.method, call.path, json=call.json, params=call.params or None, headers=headers
                )
            except httpx.TransportError:
                if not self._retry.retries_error(attempt):
                    raise
                wait = self._retry.delay(attempt)
            else:
                if not self._retry.retries_response(attempt, response):
                    return _decode(call, response)
                wait = self._retry.delay(attempt, response)
            time.sleep(wait)
            attempt += 1

    def _execute(self, call: Call) -> Any:
        return self.send(call)

    @contextmanager
    def run(self, run_id: str | None = None, *, start_step: int = 1, parent_run_id: str | None = None) -> Iterator[Run]:
        yield Run(self, run_id or f"run-{uuid.uuid4().hex[:12]}", start_step, parent_run_id)

    def runs(self, *, parent_run_id: str | None = None, limit: int = 50) -> list[models.RunSummary]:
        result: list[models.RunSummary] = self.send(calls.runs(parent_run_id, limit))
        return result

    def step(self, run_id: str, number: int) -> models.StepView:
        result: models.StepView = self.send(calls.step(run_id, number))
        return result

    def operations(self, *, run_id: str | None = None, limit: int = 100) -> list[models.Operation]:
        result: list[models.Operation] = self.send(calls.operations(run_id, limit))
        return result

    def register_predicate(
        self, name: str, cardinality: str, *, ttl_seconds: float | None = None, description: str = ""
    ) -> models.Predicate:
        result: models.Predicate = self.send(calls.register_predicate(name, cardinality, ttl_seconds, description))
        return result


class Run(_Operations):
    def __init__(self, memory: Memory, run_id: str, start_step: int, parent_run_id: str | None = None) -> None:
        self._memory = memory
        self._scope = memory._scope
        self.run_id = run_id
        self.parent_run_id = parent_run_id
        self._counter = itertools.count(start_step)
        self.step = start_step - 1

    def child(self, run_id: str | None = None, *, start_step: int = 1) -> Run:
        return Run(self._memory, run_id or f"run-{uuid.uuid4().hex[:12]}", start_step, self.run_id)

    def _execute(self, call: Call) -> Any:
        if call.method == "GET":
            return self._memory.send(call, self.run_id, self.step if self.step >= 0 else None, self.parent_run_id)
        self.step = next(self._counter)
        return self._memory.send(call, self.run_id, self.step, self.parent_run_id)
