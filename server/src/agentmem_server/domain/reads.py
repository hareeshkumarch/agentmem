from __future__ import annotations

from uuid import UUID

from pydantic import Field

from agentmem_server.domain.models import FactFilter, FactView, Input, Model, TimeFilter


class SearchHit(Model):
    fact: FactView
    score: float
    matched_by: list[str]
    anchored: bool = False


class SearchRequest(Input):
    query: str = Field(min_length=1, max_length=10_000)
    time: TimeFilter = Field(default_factory=TimeFilter)
    k: int | None = Field(default=None, ge=1)
    filters: FactFilter | None = None


class SearchResponse(Model):
    hits: list[SearchHit]
    read_id: UUID
    memory_version: str
    degraded: list[str] = Field(default_factory=list)


class ContextRequest(Input):
    query: str = Field(min_length=1, max_length=10_000)
    time: TimeFilter = Field(default_factory=TimeFilter)
    token_budget: int = Field(ge=1, le=200_000)
    k: int | None = Field(default=None, ge=1)
    filters: FactFilter | None = None


class ContextResponse(Model):
    text: str
    tokens: int
    token_counter: str
    facts: list[FactView]
    omitted: int
    read_id: UUID
    memory_version: str
    degraded: list[str] = Field(default_factory=list)
