from __future__ import annotations

from uuid import UUID

from agentmem_server.domain.models import EntityRef, Model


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
