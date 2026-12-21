from __future__ import annotations

from datetime import datetime
from uuid import UUID

from agentmem_server.domain.models import EntityRef, EpisodeView, FactView, Model, OperationView, SourceView


class TombstoneView(Model):
    id: UUID
    erasure_id: UUID
    target_kind: str
    target_id: UUID
    lineage_id: UUID | None
    subject_id: UUID | None
    predicate: str | None
    erased_at: datetime


class FactHistory(Model):
    lineage_id: UUID
    versions: list[FactView]
    operations: list[OperationView]
    sources: list[SourceView]
    tombstones: list[TombstoneView]


class EntityTimeline(Model):
    entity: EntityRef
    facts: list[FactView]
    tombstones: list[TombstoneView]


class FactProvenance(Model):
    fact: FactView
    sources: list[SourceView]
    episodes: list[EpisodeView]
    operations: list[OperationView]


class RunSummary(Model):
    run_id: str
    parent_run_id: str | None
    children: int
    first_at: datetime
    last_at: datetime
    max_step: int | None
    reads: int
    operations: int


class ReadView(Model):
    id: UUID
    query: str
    as_of: datetime | None
    known_at: datetime | None
    at: datetime
    facts: list[FactView]
    missing_fact_ids: list[UUID]


class StepView(Model):
    run_id: str
    step: int
    steps: list[int]
    at: datetime
    known: list[FactView]
    reads: list[ReadView]
    operations: list[OperationView]
    added: list[FactView]
    removed: list[FactView]
