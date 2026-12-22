from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from pydantic import Field, model_validator

from agentmem_server.domain.enums import Cardinality, ClaimOrigin, EpisodeKind, TimePrecision, ValueType
from agentmem_server.domain.models import Input


class ObjectInput(Input):
    entity: str | None = Field(default=None, min_length=1, max_length=500)
    entity_id: UUID | None = None
    entity_type: str | None = Field(default=None, max_length=100)
    value: Annotated[str, Field(max_length=4000)] | float | bool | None = None
    value_type: ValueType | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> ObjectInput:
        given = [self.entity is not None, self.entity_id is not None, self.value is not None]
        if sum(given) != 1:
            raise ValueError("give exactly one of entity, entity_id or value")
        if self.value is not None and self.value_type is ValueType.ENTITY:
            raise ValueError("value_type 'entity' needs entity or entity_id")
        return self


class FactInput(Input):
    subject: str | None = Field(default=None, min_length=1, max_length=500)
    subject_id: UUID | None = None
    subject_type: str | None = Field(default=None, max_length=100)
    predicate: str = Field(min_length=1, max_length=200)
    object: ObjectInput | None = None
    statement: str | None = Field(default=None, min_length=1, max_length=4000)
    valid_from: datetime | None = None
    valid_from_precision: TimePrecision | None = None
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    source_kind: EpisodeKind = EpisodeKind.MANUAL
    source_text: str | None = Field(default=None, min_length=1, max_length=100_000)
    author: str | None = Field(default=None, max_length=200)
    cardinality: Cardinality | None = None
    negate: bool = False
    allow_erased: bool = False
    origin: ClaimOrigin = ClaimOrigin.STATED

    @model_validator(mode="after")
    def _check(self) -> FactInput:
        if (self.subject is None) == (self.subject_id is None):
            raise ValueError("give exactly one of subject or subject_id")
        if self.object is None and not self.negate:
            raise ValueError("an asserted fact needs an object")
        return self


class CorrectionInput(Input):
    object: ObjectInput
    statement: str | None = Field(default=None, min_length=1, max_length=4000)
    valid_from: datetime | None = None
    valid_from_precision: TimePrecision | None = None
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    source_kind: EpisodeKind = EpisodeKind.USER_MESSAGE
    source_text: str | None = Field(default=None, min_length=1, max_length=100_000)
    author: str | None = Field(default=None, max_length=200)
    allow_erased: bool = False


class RetractionInput(Input):
    reason: str = Field(default="", max_length=2000)
    source_kind: EpisodeKind = EpisodeKind.USER_MESSAGE
    source_text: str | None = Field(default=None, min_length=1, max_length=100_000)
    author: str | None = Field(default=None, max_length=200)


class EpisodeInput(Input):
    kind: EpisodeKind
    content: str = Field(min_length=1, max_length=200_000)
    author: str | None = Field(default=None, max_length=200)
    occurred_at: datetime | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    extract: bool = True
    allow_erased: bool = False


class PredicateInput(Input):
    name: str = Field(min_length=1, max_length=200)
    cardinality: Cardinality
    ttl_seconds: float | None = Field(default=None, gt=0)
    description: str = Field(default="", max_length=2000)


class PredicatePatch(Input):
    cardinality: Cardinality | None = None
    ttl_seconds: float | None = Field(default=None, gt=0)
    clear_ttl: bool = False
    description: str | None = Field(default=None, max_length=2000)
