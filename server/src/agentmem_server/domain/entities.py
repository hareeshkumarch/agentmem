from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import Field

from agentmem_server.domain.models import EntityRef, EntityView, FactView, Input, Model, ScopeRef


class MergeResult(Model):
    operation_id: UUID
    source: EntityRef
    target: EntityRef
    moved_facts: int
    moved_aliases: list[str]


class SplitResult(Model):
    operation_id: UUID
    restored: EntityRef
    moved_facts: int
    restored_aliases: list[str]


class EntityCandidate(Model):
    entity: EntityRef
    candidate: EntityRef
    method: str
    score: float


class EntityEdit(Input):
    scope: ScopeRef = Field(default_factory=ScopeRef)
    name: str | None = Field(default=None, min_length=1, max_length=500)
    type: str | None = Field(default=None, min_length=1, max_length=100)


class AliasEdit(Input):
    scope: ScopeRef = Field(default_factory=ScopeRef)
    alias: str = Field(min_length=1, max_length=500)


class DistinctPair(Input):
    scope: ScopeRef = Field(default_factory=ScopeRef)
    entity_id: UUID
    candidate_id: UUID


class EntityChange(Model):
    operation_id: UUID | None
    entity: EntityView


class DistinctResult(Model):
    operation_id: UUID
    entity: EntityRef
    candidate: EntityRef


class EntityProfile(Model):
    entity: EntityView
    as_of: datetime | None
    known_at: datetime | None
    facts: list[FactView]
    mentioned_in: list[FactView]
    more: bool
