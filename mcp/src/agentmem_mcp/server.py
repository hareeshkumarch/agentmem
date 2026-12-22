from __future__ import annotations

import itertools
import os
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

import httpx
from agentmem import AgentMemError, AmbiguousEntityError, AsyncMemory
from agentmem import calls as agentmem_calls
from agentmem.calls import Call
from agentmem.models import ChangePage, Entity, EraseReport, Fact, FactHistory, Job, WriteResult
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, Field

INSTRUCTIONS = (
    "Long-term memory for this user. Load memory_context, or use memory_search, before answering questions about "
    "the user, their work or their past decisions. Save durable facts the user states with memory_remember. When "
    "the user says a stored fact is wrong, use memory_correct, or memory_retract when there is no right value. Only "
    "call memory_forget when the user explicitly asks you to forget something."
)


@dataclass
class _RunState:
    run_id: str
    steps: itertools.count[int] = field(default_factory=lambda: itertools.count(1))


@dataclass
class Settings:
    url: str
    api_key: str | None
    user: str | None
    agent: str | None
    session: str | None

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            url=os.environ.get("AGENTMEM_URL", "http://localhost:8000"),
            api_key=os.environ.get("AGENTMEM_API_KEY"),
            user=os.environ.get("AGENTMEM_USER"),
            agent=os.environ.get("AGENTMEM_AGENT", "mcp"),
            session=os.environ.get("AGENTMEM_SESSION"),
        )


class FactOut(BaseModel):
    id: UUID
    statement: str
    subject: str
    predicate: str
    value: str
    status: str
    valid_from: datetime | None
    valid_to: datetime | None


class SearchOut(BaseModel):
    facts: list[FactOut]


class WriteOut(BaseModel):
    changes: list[str]
    facts: list[FactOut]
    skipped: list[str]
    duplicate: bool


class ForgetOut(BaseModel):
    verified: bool
    deleted: dict[str, int]
    redacted: dict[str, int]
    leftover_rows: dict[str, int]
    limitations: list[str]
    erasure_id: UUID


class ContextOut(BaseModel):
    text: str
    tokens: int
    facts: list[FactOut]
    omitted: int


class ChangeOut(BaseModel):
    seq: int
    kind: str
    rule: str
    actor: str
    at: datetime
    fact_ids: list[UUID]


class ChangesOut(BaseModel):
    changes: list[ChangeOut]
    cursor: str
    more: bool


class JobOut(BaseModel):
    id: UUID
    status: str
    attempts: int
    error: str | None
    result: WriteOut | None


class HistoryOut(BaseModel):
    versions: list[FactOut]
    rules: list[str]
    sources: list[str]


def _fact(fact: Fact) -> FactOut:
    return FactOut(
        id=fact.id,
        statement=fact.statement,
        subject=fact.subject.name,
        predicate=fact.predicate,
        value=fact.object.display,
        status=fact.display_status,
        valid_from=fact.valid_from,
        valid_to=fact.valid_to,
    )


def _job(job: Job) -> JobOut:
    return JobOut(
        id=job.id,
        status=job.status,
        attempts=job.attempts,
        error=job.error,
        result=_write(WriteResult.model_validate(job.result)) if job.result is not None else None,
    )


def _write(result: WriteResult) -> WriteOut:
    return WriteOut(
        changes=[f"{change.rule}: {change.explanation}" for change in result.changes],
        facts=[_fact(fact) for fact in result.facts],
        skipped=result.skipped,
        duplicate=result.duplicate,
    )


def _forget_target(fact_id: UUID | None, text: str | None, entity: str | None) -> str:
    given = {"fact": fact_id, "text": text, "entity": entity}
    chosen = [name for name, item in given.items() if item is not None]
    if len(chosen) != 1:
        raise ToolError("give exactly one of fact_id, text or entity")
    return chosen[0]


def _pick(found: list[Entity], name: str) -> UUID:
    try:
        return agentmem_calls.pick_entity(found, name).id
    except AmbiguousEntityError as exc:
        raise ToolError(f"{exc.code}: {exc.message}") from exc


def _fact_body(
    subject: str,
    predicate: str,
    entity: str | None,
    value: str | None,
    cardinality: str | None,
    valid_from: datetime | None,
    allow_erased: bool,
) -> dict[str, Any]:
    if (entity is None) == (value is None):
        raise ToolError("give exactly one of entity or value")
    if valid_from is not None and valid_from.tzinfo is None:
        raise ToolError("valid_from needs a timezone offset, for example 2026-12-01T00:00:00+05:30")
    body: dict[str, Any] = {
        "subject": subject,
        "predicate": predicate,
        "object": agentmem_calls.object_body(entity, None, value, None, None),
        "source_kind": "agent_message",
        "allow_erased": allow_erased,
    }
    if cardinality is not None:
        body["cardinality"] = cardinality
    if valid_from is not None:
        body["valid_from"] = valid_from.isoformat()
    return body


class _Tracker:
    def __init__(self) -> None:
        self._runs: dict[str, _RunState] = {}

    def next_step(self, ctx: Context) -> tuple[str, int]:
        headers = ctx.headers or {}
        key = headers.get("mcp-session-id") or "process"
        state = self._runs.get(key)
        if state is None:
            state = _RunState(run_id=f"mcp-{uuid.uuid4().hex[:12]}")
            self._runs[key] = state
        return state.run_id, next(state.steps)


def build_server(settings: Settings, http_client: httpx.AsyncClient | None = None) -> MCPServer:
    server = MCPServer(name="agentmem", instructions=INSTRUCTIONS)
    tracker = _Tracker()

    def memory() -> AsyncMemory:
        return AsyncMemory(
            settings.url,
            settings.api_key,
            user=settings.user,
            agent=settings.agent,
            session=settings.session,
            actor="mcp",
            http_client=http_client,
        )

    def scope() -> agentmem_calls.Scope:
        return agentmem_calls.Scope(settings.user, settings.agent, settings.session)

    async def send(ctx: Context, call: Call) -> Any:
        run_id, step = tracker.next_step(ctx)
        client = memory()
        try:
            async with client.run(run_id, start_step=step) as run:
                return await run.send(call)
        except AgentMemError as exc:
            raise ToolError(f"{exc.code}: {exc.message}") from exc
        finally:
            await client.close()

    @server.tool(description="Look up what memory holds about a question, optionally as it was on a past date.")
    async def memory_search(
        query: Annotated[str, Field(description="What to look up, in plain words")],
        ctx: Context,
        as_of: Annotated[datetime | None, Field(description="ISO 8601 time to answer as of, with timezone")] = None,
        limit: Annotated[int, Field(ge=1, le=50)] = 10,
    ) -> SearchOut:
        result = await send(ctx, agentmem_calls.search(scope(), query, as_of, None, False, limit))
        return SearchOut(facts=[_fact(hit.fact) for hit in result.hits])

    @server.tool(description="Save something durable the user said or a decision that was made.")
    async def memory_remember(
        text: Annotated[str, Field(description="The user's words or the decision, as a full sentence")],
        ctx: Context,
        author: Annotated[str | None, Field(description="Who said it, when known")] = None,
        allow_erased: Annotated[
            bool, Field(description="True only when the user asks to save again something they had erased")
        ] = False,
    ) -> WriteOut:
        result: WriteResult = await send(
            ctx, agentmem_calls.ingest(scope(), text, "user_message", author, None, None, True, allow_erased)
        )
        return _write(result)

    @server.tool(description="Fix a stored fact the user says is wrong. Give the fact id from memory_search.")
    async def memory_correct(
        fact_id: UUID,
        correct_value: Annotated[str, Field(description="The right value")],
        ctx: Context,
        value_is_entity: Annotated[
            bool, Field(description="True when the value names a person, place or thing")
        ] = True,
    ) -> WriteOut:
        body = {
            "object": agentmem_calls.object_body(
                correct_value if value_is_entity else None,
                None,
                None if value_is_entity else correct_value,
                None,
                None,
            )
        }
        result: WriteResult = await send(ctx, agentmem_calls.correct(scope(), fact_id, body))
        return _write(result)

    @server.tool(
        description="Permanently erase a fact, or everything about a named thing, when the user asks. "
        "Returns a report that checks nothing is left."
    )
    async def memory_forget(
        ctx: Context,
        fact_id: Annotated[UUID | None, Field(description="A fact id from memory_search")] = None,
        text: Annotated[str | None, Field(description="Exact words to erase wherever they appear")] = None,
        entity: Annotated[
            str | None, Field(description="The name of a person, place or thing to erase with every fact about it")
        ] = None,
        reason: str = "",
    ) -> ForgetOut:
        target = _forget_target(fact_id, text, entity)
        entity_id = None
        if entity is not None:
            entity_id = _pick(
                await send(ctx, agentmem_calls.entities(scope(), entity, agentmem_calls.ENTITY_LOOKUP_LIMIT)), entity
            )
        ids = {
            "fact_id": str(fact_id) if fact_id else None,
            "text": text,
            "entity_id": str(entity_id) if entity_id else None,
        }
        report: EraseReport = await send(ctx, agentmem_calls.erase(scope(), target, ids, reason, preview=False))
        return ForgetOut(
            verified=report.verified,
            deleted=report.deleted,
            redacted=report.redacted,
            leftover_rows=report.leftover_rows,
            limitations=report.limitations,
            erasure_id=report.erasure_id,
        )

    @server.tool(
        description="Get a compact block of what memory holds that is relevant to a task, sized to a token budget, "
        "with dates and recent changes. Use it to load context before answering."
    )
    async def memory_context(
        query: Annotated[str, Field(description="The task or question to load memory for")],
        ctx: Context,
        token_budget: Annotated[int, Field(ge=50, le=20_000, description="Largest block size in tokens")] = 800,
        as_of: Annotated[datetime | None, Field(description="ISO 8601 time to answer as of, with timezone")] = None,
    ) -> ContextOut:
        result = await send(ctx, agentmem_calls.context(scope(), query, token_budget, as_of, None, None))
        return ContextOut(
            text=result.text,
            tokens=result.tokens,
            facts=[_fact(fact) for fact in result.facts],
            omitted=result.omitted,
        )

    @server.tool(
        description="Save one structured fact directly, without extraction: a subject, a predicate in snake_case "
        "and either a named thing (entity) or a plain value."
    )
    async def memory_remember_fact(
        subject: Annotated[str, Field(description="Who or what the fact is about")],
        predicate: Annotated[str, Field(description="The attribute, for example lives_in or prefers_drink")],
        ctx: Context,
        entity: Annotated[str | None, Field(description="A person, place or thing as the value")] = None,
        value: Annotated[str | None, Field(description="A plain value such as a number or phrase")] = None,
        cardinality: Annotated[
            str | None, Field(description="one or many; needed the first time a predicate is used")
        ] = None,
        valid_from: Annotated[datetime | None, Field(description="When it became true, with timezone")] = None,
        allow_erased: Annotated[
            bool, Field(description="True only when the user asks to save again something they had erased")
        ] = False,
    ) -> WriteOut:
        body = _fact_body(subject, predicate, entity, value, cardinality, valid_from, allow_erased)
        result: WriteResult = await send(ctx, agentmem_calls.remember_fact(scope(), body))
        return _write(result)

    @server.tool(
        description="Mark a stored fact as never true, keeping its history. Use it when the user says a fact was "
        "wrong and gives no replacement; use memory_forget only when they ask for it to be erased."
    )
    async def memory_retract(
        fact_id: Annotated[UUID, Field(description="A fact id from memory_search")],
        ctx: Context,
        reason: str = "",
    ) -> WriteOut:
        result: WriteResult = await send(ctx, agentmem_calls.retract(scope(), fact_id, reason, None))
        return _write(result)

    @server.tool(
        description="Share a fact from this agent's or session's memory with a wider scope, so other agents for "
        "the same user (to='user') or the whole project (to='project') can read it."
    )
    async def memory_publish(
        fact_id: Annotated[UUID, Field(description="A fact id from memory_search")],
        to: Annotated[Literal["user", "project"], Field(description="Where to share it")],
        ctx: Context,
    ) -> WriteOut:
        result: WriteResult = await send(ctx, agentmem_calls.publish(scope(), fact_id, to))
        return _write(result)

    @server.tool(
        description="List what changed in memory since a cursor from an earlier call; leave since empty to start "
        "from the beginning. Pass the returned cursor next time."
    )
    async def memory_changes(
        ctx: Context,
        since: Annotated[str | None, Field(description="The cursor an earlier call returned")] = None,
        limit: Annotated[int, Field(ge=1, le=500)] = 100,
    ) -> ChangesOut:
        page: ChangePage = await send(ctx, agentmem_calls.changes(scope(), since, limit))
        return ChangesOut(
            changes=[
                ChangeOut(
                    seq=change.seq,
                    kind=change.kind,
                    rule=change.rule,
                    actor=change.actor,
                    at=change.at,
                    fact_ids=change.fact_ids,
                )
                for change in page.changes
            ],
            cursor=page.cursor,
            more=page.more,
        )

    @server.tool(
        description="Save what the user said in the background and return at once; check on it with "
        "memory_job. Use it for long text."
    )
    async def memory_remember_later(
        text: Annotated[str, Field(description="The user's words or the decision")],
        ctx: Context,
        author: Annotated[str | None, Field(description="Who said it, when known")] = None,
    ) -> JobOut:
        job: Job = await send(ctx, agentmem_calls.ingest_later(scope(), text, "user_message", author, None, None, True))
        return _job(job)

    @server.tool(description="Check a background save started with memory_remember_later.")
    async def memory_job(job_id: UUID, ctx: Context) -> JobOut:
        job: Job = await send(ctx, agentmem_calls.job(job_id))
        return _job(job)

    @server.tool(description="Show how a stored fact changed over time and where each version came from.")
    async def memory_history(fact_id: UUID, ctx: Context) -> HistoryOut:
        history: FactHistory = await send(ctx, agentmem_calls.history(scope(), fact_id))
        return HistoryOut(
            versions=[_fact(fact) for fact in history.versions],
            rules=[operation.rule for operation in history.operations],
            sources=[source.excerpt or source.kind for source in history.sources],
        )

    return server


def main() -> None:
    build_server(Settings.from_env()).run("stdio")
