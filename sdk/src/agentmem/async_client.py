from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any
from uuid import UUID

import httpx

from agentmem import calls, models
from agentmem.calls import Call, Filters, Scope, Value
from agentmem.client import DEFAULT_URL, _decode, _fact_body, _headers, _run_headers
from agentmem.retry import RetryPolicy, idempotency_headers


class AsyncMemory:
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
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._scope = Scope(user=user, agent=agent, session=session)
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(base_url=url, timeout=timeout)
        self._headers = _headers(api_key, actor)
        self._retry = retry or RetryPolicy()
        self._run_id: str | None = None
        self._parent_run_id: str | None = None
        self._step: int | None = None

    async def __aenter__(self) -> AsyncMemory:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def send(self, call: Call) -> Any:
        if self._run_id is not None and call.method != "GET":
            self._step = (self._step or 0) + 1
        headers = {
            **self._headers,
            **_run_headers(self._run_id, self._step, self._parent_run_id),
            **idempotency_headers(call),
        }
        attempt = 0
        while True:
            try:
                response = await self._client.request(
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
            await asyncio.sleep(wait)
            attempt += 1

    @asynccontextmanager
    async def run(
        self, run_id: str | None = None, *, start_step: int = 1, parent_run_id: str | None = None
    ) -> AsyncIterator[AsyncMemory]:
        child = AsyncMemory.__new__(AsyncMemory)
        child._scope = self._scope
        child._owns_client = False
        child._client = self._client
        child._headers = self._headers
        child._retry = self._retry
        child._run_id = run_id or f"run-{uuid.uuid4().hex[:12]}"
        child._step = start_step - 1
        child._parent_run_id = parent_run_id if parent_run_id is not None else self._run_id
        yield child

    @property
    def run_id(self) -> str | None:
        return self._run_id

    @property
    def step(self) -> int | None:
        return self._step

    async def remember(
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
        result: models.WriteResult = await self.send(
            calls.ingest(self._scope, text, kind, author, occurred_at, metadata, extract, allow_erased)
        )
        return result

    async def remember_later(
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
        result: models.Job = await self.send(
            calls.ingest_later(self._scope, text, kind, author, occurred_at, metadata, extract, allow_erased)
        )
        return result

    async def job(self, job_id: UUID) -> models.Job:
        result: models.Job = await self.send(calls.job(job_id))
        return result

    async def jobs(self, *, status: str | None = None, run_id: str | None = None, limit: int = 50) -> list[models.Job]:
        result: list[models.Job] = await self.send(calls.jobs(status, run_id, limit))
        return result

    async def cancel_job(self, job_id: UUID) -> models.Job:
        result: models.Job = await self.send(calls.cancel_job(job_id))
        return result

    async def retry_job(self, job_id: UUID) -> models.Job:
        result: models.Job = await self.send(calls.retry_job(job_id))
        return result

    async def wait_for_job(self, job_id: UUID, *, timeout: float = 60.0, poll: float = 0.5) -> models.Job:
        if poll <= 0:
            raise ValueError("poll must be positive")
        deadline = time.monotonic() + timeout
        while True:
            current = await self.job(job_id)
            if current.finished:
                return current
            if time.monotonic() >= deadline:
                raise TimeoutError(f"job {job_id} is still {current.status} after {timeout} seconds")
            await asyncio.sleep(poll)

    async def publish(self, fact_id: UUID, *, to: str) -> models.WriteResult:
        result: models.WriteResult = await self.send(calls.publish(self._scope, fact_id, to))
        return result

    async def policy(self) -> models.Policy:
        result: models.Policy = await self.send(calls.policy())
        return result

    async def set_policy(self, **policy: Any) -> models.Policy:
        result: models.Policy = await self.send(calls.set_policy(policy))
        return result

    async def project(self) -> models.ProjectInfo:
        result: models.ProjectInfo = await self.send(calls.project())
        return result

    async def memory_version(self) -> str:
        result: models.Version = await self.send(calls.memory_version())
        return result.memory_version

    async def changes(self, since: str | None = None, *, limit: int = 100) -> models.ChangePage:
        result: models.ChangePage = await self.send(calls.changes(self._scope, since, limit))
        return result

    async def remember_facts(self, facts: Sequence[Mapping[str, Any]], *, atomic: bool = True) -> models.BatchResult:
        result: models.BatchResult = await self.send(calls.remember_facts(self._scope, facts, atomic))
        return result

    async def remember_fact(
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
        result: models.WriteResult = await self.send(calls.remember_fact(self._scope, body))
        return result

    async def correct(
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
        result: models.WriteResult = await self.send(calls.correct(self._scope, fact_id, body))
        return result

    async def retract(self, fact_id: UUID, *, reason: str = "", source_text: str | None = None) -> models.WriteResult:
        result: models.WriteResult = await self.send(calls.retract(self._scope, fact_id, reason, source_text))
        return result

    async def search(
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
        result: models.SearchResult = await self.send(
            calls.search(
                self._scope, query, as_of, known_at, include_history, k, Filters(predicates, entity_ids, statuses)
            )
        )
        return result.hits

    async def context(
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
        result: models.ContextResult = await self.send(
            calls.context(
                self._scope, query, token_budget, as_of, known_at, k, Filters(predicates, entity_ids, statuses)
            )
        )
        return result

    async def facts(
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
        result: list[models.Fact] = await self.send(
            calls.facts(self._scope, as_of, known_at, include_history, entity_id, predicate, limit, offset)
        )
        return result

    async def forget(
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
        report: models.EraseReport = await self.send(
            await self._erase_call(fact_id, entity, entity_id, episode_id, text, everything, reason, preview=False)
        )
        return report

    async def preview_forget(
        self,
        *,
        fact_id: UUID | None = None,
        entity: str | None = None,
        entity_id: UUID | None = None,
        episode_id: UUID | None = None,
        text: str | None = None,
        everything: bool = False,
    ) -> models.ErasePreview:
        preview: models.ErasePreview = await self.send(
            await self._erase_call(fact_id, entity, entity_id, episode_id, text, everything, "", preview=True)
        )
        return preview

    async def _erase_call(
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
        if chosen[0] == "entity" and entity_id is None and entity is not None:
            found: list[models.Entity] = await self.send(calls.entities(self._scope, entity, calls.ENTITY_LOOKUP_LIMIT))
            entity_id = calls.pick_entity(found, entity).id
        ids = {
            "fact_id": str(fact_id) if fact_id else None,
            "entity_id": str(entity_id) if entity_id else None,
            "episode_id": str(episode_id) if episode_id else None,
            "text": text,
        }
        return calls.erase(self._scope, chosen[0], ids, reason, preview)

    async def history(self, fact_id: UUID) -> models.FactHistory:
        result: models.FactHistory = await self.send(calls.history(self._scope, fact_id))
        return result

    async def entities(self, query: str | None = None, *, limit: int = 200) -> list[models.Entity]:
        result: list[models.Entity] = await self.send(calls.entities(self._scope, query, limit))
        return result

    async def timeline(self, entity_id: UUID) -> models.EntityTimeline:
        result: models.EntityTimeline = await self.send(calls.timeline(self._scope, entity_id))
        return result

    async def runs(self, *, parent_run_id: str | None = None, limit: int = 50) -> list[models.RunSummary]:
        result: list[models.RunSummary] = await self.send(calls.runs(parent_run_id, limit))
        return result

    async def operations(self, *, run_id: str | None = None, limit: int = 100) -> list[models.Operation]:
        result: list[models.Operation] = await self.send(calls.operations(run_id, limit))
        return result

    async def register_predicate(
        self, name: str, cardinality: str, *, ttl_seconds: float | None = None, description: str = ""
    ) -> models.Predicate:
        result: models.Predicate = await self.send(
            calls.register_predicate(name, cardinality, ttl_seconds, description)
        )
        return result

    async def possible_duplicates(self, entity_id: UUID | None = None) -> list[models.EntityCandidate]:
        result: list[models.EntityCandidate] = await self.send(calls.entity_candidates(self._scope, entity_id))
        return result

    async def merge_entities(self, source_id: UUID, *, into: UUID) -> models.MergeResult:
        result: models.MergeResult = await self.send(calls.merge_entities(self._scope, source_id, into))
        return result

    async def entity_profile(
        self,
        entity_id: UUID,
        *,
        as_of: datetime | None = None,
        known_at: datetime | None = None,
        limit: int = 200,
    ) -> models.EntityProfile:
        result: models.EntityProfile = await self.send(
            calls.entity_profile(self._scope, entity_id, as_of, known_at, limit)
        )
        return result

    async def edit_entity(
        self, entity_id: UUID, *, name: str | None = None, entity_type: str | None = None
    ) -> models.EntityChange:
        result: models.EntityChange = await self.send(calls.edit_entity(self._scope, entity_id, name, entity_type))
        return result

    async def add_alias(self, entity_id: UUID, alias: str) -> models.EntityChange:
        result: models.EntityChange = await self.send(calls.add_alias(self._scope, entity_id, alias))
        return result

    async def remove_alias(self, entity_id: UUID, alias: str) -> models.EntityChange:
        result: models.EntityChange = await self.send(calls.remove_alias(self._scope, entity_id, alias))
        return result

    async def keep_apart(self, entity_id: UUID, candidate_id: UUID) -> models.DistinctResult:
        result: models.DistinctResult = await self.send(calls.keep_apart(self._scope, entity_id, candidate_id))
        return result

    async def split_merge(self, merge_operation_id: UUID) -> models.SplitResult:
        result: models.SplitResult = await self.send(calls.split_merge(merge_operation_id))
        return result

    async def step_view(self, run_id: str, number: int) -> models.StepView:
        result: models.StepView = await self.send(calls.step(run_id, number))
        return result
