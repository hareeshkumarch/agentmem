from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator, model_validator

from agentmem_server.domain.enums import (
    Cardinality,
    ClaimOrigin,
    DisplayStatus,
    EndReason,
    EpisodeKind,
    FactStatus,
    OperationKind,
    PredicateOrigin,
    ScopeKind,
    TimePrecision,
    ValueType,
)
from agentmem_server.domain.values import ScalarValue, ensure_aware


class Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


def _reject_nul(value: object) -> None:
    if isinstance(value, str):
        if "\x00" in value:
            raise ValueError("text cannot contain NUL characters")
    elif isinstance(value, dict):
        for key, item in value.items():
            _reject_nul(key)
            _reject_nul(item)
    elif isinstance(value, list | tuple):
        for item in value:
            _reject_nul(item)


def no_nul(value: str) -> str:
    _reject_nul(value)
    return value


NulFree = Annotated[str, AfterValidator(no_nul)]


class Input(Model):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    @model_validator(mode="before")
    @classmethod
    def _no_nul(cls, data: Any) -> Any:
        _reject_nul(data)
        return data


class ScopeRef(Input):
    user: str | None = Field(default=None, min_length=1, max_length=200)
    agent: str | None = Field(default=None, min_length=1, max_length=200)
    session: str | None = Field(default=None, min_length=1, max_length=200)

    @field_validator("user", "agent", "session")
    @classmethod
    def _not_blank(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("scope names cannot be blank")
        return value

    def segments(self) -> list[tuple[ScopeKind, str]]:
        ordered = (
            (ScopeKind.USER, self.user),
            (ScopeKind.AGENT, self.agent),
            (ScopeKind.SESSION, self.session),
        )
        return [(kind, name.strip()) for kind, name in ordered if name is not None and name.strip()]


class ScopeView(Model):
    id: UUID
    kind: ScopeKind
    name: str
    parent_id: UUID | None
    path: list[str]


class EntityRef(Model):
    id: UUID
    name: str
    type: str | None = None


class EntityView(Model):
    id: UUID
    scope_id: UUID
    name: str
    type: str | None
    aliases: list[str]
    created_at: datetime


class PredicateView(Model):
    name: str
    cardinality: Cardinality
    ttl_seconds: float | None
    description: str
    origin: PredicateOrigin
    created_at: datetime
    updated_at: datetime


class FactObjectView(Model):
    value_type: ValueType
    entity: EntityRef | None = None
    value: ScalarValue | None = None
    display: str


class FactView(Model):
    id: UUID
    lineage_id: UUID
    scope_id: UUID
    subject: EntityRef
    predicate: str
    cardinality: Cardinality
    object: FactObjectView
    statement: str
    confidence: float
    trust: int
    status: FactStatus
    end_reason: EndReason | None
    display_status: DisplayStatus
    valid_from: datetime | None
    valid_to: datetime | None
    valid_from_precision: TimePrecision
    recorded_at: datetime
    superseded_at: datetime | None
    superseded_by: UUID | None
    last_confirmed_at: datetime
    reinforcement_count: int
    origin: ClaimOrigin


class EpisodeView(Model):
    id: UUID
    scope_id: UUID
    kind: EpisodeKind
    author: str | None
    run_id: str | None
    step: int | None
    content: str
    metadata: dict[str, Any]
    occurred_at: datetime
    recorded_at: datetime
    redacted_at: datetime | None


class SourceView(Model):
    episode_id: UUID
    kind: EpisodeKind
    author: str | None
    run_id: str | None
    step: int | None
    occurred_at: datetime
    span_start: int | None
    span_end: int | None
    excerpt: str | None
    extractor_version: str
    redacted: bool


class OperationView(Model):
    id: UUID
    seq: int
    scope_id: UUID | None
    kind: OperationKind
    actor: str
    run_id: str | None
    step: int | None
    rule: str
    fact_ids: list[UUID]
    payload: dict[str, Any]
    at: datetime


class AppliedChange(Model):
    rule: str
    explanation: str
    predicate: str
    subject: EntityRef
    fact_ids: list[UUID]
    result_fact_id: UUID | None


class WriteResult(Model):
    episode_id: UUID | None
    duplicate: bool = False
    changes: list[AppliedChange] = Field(default_factory=list)
    facts: list[FactView] = Field(default_factory=list)
    skipped: list[str] = Field(default_factory=list)


class TimeFilter(Input):
    as_of: datetime | None = None
    known_at: datetime | None = None
    include_history: bool = False

    @field_validator("as_of", "known_at")
    @classmethod
    def _aware(cls, value: datetime | None) -> datetime | None:
        return ensure_aware(value) if value is not None else None

    @model_validator(mode="after")
    def _history_excludes_points(self) -> TimeFilter:
        if self.include_history and self.as_of is not None:
            raise ValueError("include_history and as_of cannot be combined")
        return self


class FactFilter(Input):
    predicates: list[str] | None = Field(default=None, max_length=100)
    entity_ids: list[UUID] | None = Field(default=None, max_length=100)
    statuses: list[FactStatus] | None = None
