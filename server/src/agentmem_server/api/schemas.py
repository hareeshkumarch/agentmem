from __future__ import annotations

from uuid import UUID

from pydantic import Field

from agentmem_server.domain.enums import ScopeKind
from agentmem_server.domain.erasure import EraseRequest
from agentmem_server.domain.inputs import CorrectionInput, EpisodeInput, FactInput, RetractionInput
from agentmem_server.domain.models import Model, ScopeRef
from agentmem_server.domain.reads import ContextRequest, SearchRequest


class EpisodeBody(Model):
    scope: ScopeRef = Field(default_factory=ScopeRef)
    episode: EpisodeInput


class FactBody(Model):
    scope: ScopeRef = Field(default_factory=ScopeRef)
    fact: FactInput


class BatchBody(Model):
    scope: ScopeRef = Field(default_factory=ScopeRef)
    facts: list[FactInput] = Field(min_length=1)
    atomic: bool = True


class PublishBody(Model):
    scope: ScopeRef = Field(default_factory=ScopeRef)
    to: ScopeKind


class CorrectionBody(Model):
    scope: ScopeRef = Field(default_factory=ScopeRef)
    correction: CorrectionInput


class RetractionBody(Model):
    scope: ScopeRef = Field(default_factory=ScopeRef)
    retraction: RetractionInput = Field(default_factory=RetractionInput)


class SearchBody(SearchRequest):
    scope: ScopeRef = Field(default_factory=ScopeRef)


class ContextBody(ContextRequest):
    scope: ScopeRef = Field(default_factory=ScopeRef)


class EraseBody(EraseRequest):
    scope: ScopeRef = Field(default_factory=ScopeRef)


class ProjectInfo(Model):
    id: UUID
    name: str
    embedding_model: str
    extraction: str | None
    token_counter: str


class MergeBody(Model):
    scope: ScopeRef = Field(default_factory=ScopeRef)
    into: UUID


class VersionView(Model):
    memory_version: str
