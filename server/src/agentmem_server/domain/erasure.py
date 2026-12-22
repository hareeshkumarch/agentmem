from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import Field, model_validator

from agentmem_server.domain.enums import EraseTargetKind
from agentmem_server.domain.models import Input, Model


class EraseRequest(Input):
    target: EraseTargetKind
    fact_id: UUID | None = None
    entity_id: UUID | None = None
    episode_id: UUID | None = None
    text: str | None = Field(default=None, min_length=1, max_length=10_000)
    reason: str = Field(default="", max_length=2000)

    @model_validator(mode="after")
    def _target_matches(self) -> EraseRequest:
        required = {
            EraseTargetKind.FACT: self.fact_id,
            EraseTargetKind.ENTITY: self.entity_id,
            EraseTargetKind.EPISODE: self.episode_id,
            EraseTargetKind.TEXT: self.text,
            EraseTargetKind.SCOPE: True,
        }
        if required[self.target] is None:
            raise ValueError(f"erase target {self.target.value!r} needs its identifier")
        return self


class ProbeSeverity(StrEnum):
    REQUIRED = "required"
    ADVISORY = "advisory"


class PlannedFact(Model):
    id: UUID
    lineage_id: UUID
    statement: str
    predicate: str
    valid_from: datetime | None
    valid_to: datetime | None


class PlannedEntity(Model):
    id: UUID
    name: str
    orphaned: bool


class PlannedEpisode(Model):
    id: UUID
    kind: str
    action: str
    excerpt: str


class ErasePreview(Model):
    target: EraseTargetKind
    facts: list[PlannedFact]
    entities: list[PlannedEntity]
    episodes: list[PlannedEpisode]
    scopes: list[UUID]
    reads_to_redact: int
    probe_count: int
    limitations: list[str]


class ProbeResult(Model):
    probe_hash: str
    source: str
    severity: ProbeSeverity
    hits: dict[str, int]
    vector_hits: int


class EraseReport(Model):
    erasure_id: UUID
    target: EraseTargetKind
    verified: bool
    deleted: dict[str, int]
    redacted: dict[str, int]
    leftover_rows: dict[str, int]
    probes: list[ProbeResult]
    advisory_hits: int
    scanned_scopes: int
    limitations: list[str]
    erased_at: datetime
