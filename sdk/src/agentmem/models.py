from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class EntityRef(_Model):
    id: UUID
    name: str
    type: str | None = None


class FactObject(_Model):
    value_type: str
    entity: EntityRef | None = None
    value: str | float | bool | None = None
    display: str


class Fact(_Model):
    id: UUID
    lineage_id: UUID
    scope_id: UUID
    subject: EntityRef
    predicate: str
    cardinality: str
    object: FactObject
    statement: str
    confidence: float
    trust: int
    status: str
    end_reason: str | None
    display_status: str
    valid_from: datetime | None
    valid_to: datetime | None
    valid_from_precision: str
    recorded_at: datetime
    superseded_at: datetime | None
    superseded_by: UUID | None
    last_confirmed_at: datetime
    reinforcement_count: int
    origin: str = "stated"


class Change(_Model):
    rule: str
    explanation: str
    predicate: str
    subject: EntityRef
    fact_ids: list[UUID]
    result_fact_id: UUID | None


class WriteResult(_Model):
    episode_id: UUID | None
    duplicate: bool
    changes: list[Change]
    facts: list[Fact]
    skipped: list[str]


class SearchHit(_Model):
    fact: Fact
    score: float
    matched_by: list[str]
    anchored: bool = False


class SearchResult(_Model):
    hits: list[SearchHit]
    read_id: str
    memory_version: str
    degraded: list[str] = []


class ContextResult(_Model):
    text: str
    tokens: int
    token_counter: str
    facts: list[Fact]
    omitted: int
    read_id: str
    memory_version: str
    degraded: list[str] = []


class Entity(_Model):
    id: UUID
    scope_id: UUID
    name: str
    type: str | None
    aliases: list[str]
    created_at: datetime


class Operation(_Model):
    id: UUID
    seq: int
    scope_id: UUID | None
    kind: str
    actor: str
    run_id: str | None
    step: int | None
    rule: str
    fact_ids: list[UUID]
    payload: dict[str, Any]
    at: datetime


class Source(_Model):
    episode_id: UUID
    kind: str
    author: str | None
    run_id: str | None
    step: int | None
    occurred_at: datetime
    span_start: int | None
    span_end: int | None
    excerpt: str | None
    extractor_version: str
    redacted: bool


class Tombstone(_Model):
    id: UUID
    erasure_id: UUID
    target_kind: str
    target_id: UUID
    lineage_id: UUID | None
    subject_id: UUID | None
    predicate: str | None
    erased_at: datetime


class FactHistory(_Model):
    lineage_id: UUID
    versions: list[Fact]
    operations: list[Operation]
    sources: list[Source]
    tombstones: list[Tombstone]


class EntityTimeline(_Model):
    entity: EntityRef
    facts: list[Fact]
    tombstones: list[Tombstone]


class ReadRecord(_Model):
    id: UUID
    query: str
    as_of: datetime | None
    known_at: datetime | None
    at: datetime
    facts: list[Fact]
    missing_fact_ids: list[UUID]


class StepView(_Model):
    run_id: str
    step: int
    steps: list[int]
    at: datetime
    known: list[Fact]
    reads: list[ReadRecord]
    operations: list[Operation]
    added: list[Fact]
    removed: list[Fact]


class PlannedFact(_Model):
    id: UUID
    lineage_id: UUID
    statement: str
    predicate: str
    valid_from: datetime | None
    valid_to: datetime | None


class PlannedEntity(_Model):
    id: UUID
    name: str
    orphaned: bool


class PlannedEpisode(_Model):
    id: UUID
    kind: str
    action: str
    excerpt: str


class ErasePreview(_Model):
    target: str
    facts: list[PlannedFact]
    entities: list[PlannedEntity]
    episodes: list[PlannedEpisode]
    scopes: list[UUID]
    reads_to_redact: int
    probe_count: int
    limitations: list[str]


class ProbeResult(_Model):
    probe_hash: str
    source: str
    severity: str
    hits: dict[str, int]
    vector_hits: int


class EraseReport(_Model):
    erasure_id: UUID
    target: str
    verified: bool
    deleted: dict[str, int]
    redacted: dict[str, int]
    leftover_rows: dict[str, int]
    probes: list[ProbeResult]
    advisory_hits: int
    scanned_scopes: int
    limitations: list[str]
    erased_at: datetime


class Predicate(_Model):
    name: str
    cardinality: str
    ttl_seconds: float | None
    description: str
    origin: str
    created_at: datetime
    updated_at: datetime


class EntityCandidate(_Model):
    entity: EntityRef
    candidate: EntityRef
    method: str
    score: float


class MergeResult(_Model):
    operation_id: UUID
    source: EntityRef
    target: EntityRef
    moved_facts: int
    moved_aliases: list[str]


class SplitResult(_Model):
    operation_id: UUID
    restored: EntityRef
    moved_facts: int
    restored_aliases: list[str]


class Job(_Model):
    id: UUID
    kind: str
    status: str
    attempts: int
    max_attempts: int
    run_id: str | None
    step: int | None
    cancel_requested: bool
    result: dict[str, Any] | None
    error_code: str | None
    error: str | None
    run_after: datetime
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None

    @property
    def finished(self) -> bool:
        return self.finished_at is not None

    def write_result(self) -> WriteResult | None:
        return WriteResult.model_validate(self.result) if self.result is not None else None


class ChangePage(_Model):
    changes: list[Operation]
    cursor: str
    more: bool


class Version(_Model):
    memory_version: str


class BatchItem(_Model):
    index: int
    ok: bool
    result: WriteResult | None = None
    error_code: str | None = None
    error: str | None = None


class BatchResult(_Model):
    items: list[BatchItem]
    applied: int
    atomic: bool


class RunSummary(_Model):
    run_id: str
    parent_run_id: str | None
    children: int
    first_at: datetime
    last_at: datetime
    max_step: int | None
    reads: int
    operations: int


class ProjectInfo(_Model):
    id: UUID
    name: str
    embedding_model: str
    extraction: str | None
    token_counter: str


class Policy(_Model):
    version: int
    policy: dict[str, Any]
    actor: str | None
    created_at: datetime | None


class EntityChange(_Model):
    operation_id: UUID | None
    entity: Entity


class DistinctResult(_Model):
    operation_id: UUID
    entity: EntityRef
    candidate: EntityRef


class EntityProfile(_Model):
    entity: Entity
    as_of: datetime | None
    known_at: datetime | None
    facts: list[Fact]
    mentioned_in: list[Fact]
    more: bool
