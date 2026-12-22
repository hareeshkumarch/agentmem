from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field

from agentmem_server.domain.enums import Cardinality, ClaimOrigin, EpisodeKind, Polarity, TimePrecision, ValueType


class ExtractedClaim(BaseModel):
    model_config = ConfigDict(extra="ignore")

    subject: str = Field(min_length=1)
    subject_type: str | None = None
    subject_ref: str | None = None
    subject_is_new: bool = False
    subject_local_ref: str | None = None
    predicate: str = Field(min_length=1)
    predicate_description: str = ""
    cardinality: Cardinality
    object_entity: str | None = None
    object_entity_type: str | None = None
    object_ref: str | None = None
    object_is_new: bool = False
    object_local_ref: str | None = None
    object_value: str | None = None
    value_type: ValueType
    statement: str = Field(min_length=1)
    valid_from: str | None = None
    valid_from_precision: TimePrecision = TimePrecision.UNKNOWN
    polarity: Polarity = Polarity.ASSERT
    replaces_value: str | None = None
    origin: ClaimOrigin = ClaimOrigin.STATED
    confidence: float = Field(ge=0.0, le=1.0)
    evidence: str = ""


class KnownEntity(BaseModel):
    ref: str
    name: str
    type: str | None


class RelatedFact(BaseModel):
    subject: str
    subject_ref: str
    predicate: str
    value: str
    value_ref: str | None
    statement: str
    valid_from: datetime | None


class KnownPredicate(BaseModel):
    name: str
    cardinality: Cardinality
    description: str


class ExtractionRequest(BaseModel):
    content: str
    kind: EpisodeKind
    author: str | None
    occurred_at: datetime
    related_facts: Sequence[RelatedFact]
    known_entities: Sequence[KnownEntity]
    known_predicates: Sequence[KnownPredicate]


class Extractor(Protocol):
    @property
    def version(self) -> str: ...

    def extract(self, request: ExtractionRequest) -> list[ExtractedClaim]: ...
