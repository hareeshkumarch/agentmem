from __future__ import annotations

from datetime import datetime

from pydantic import Field, field_validator

from agentmem_server.domain.enums import ClaimOrigin
from agentmem_server.domain.models import Input, Model
from agentmem_server.domain.values import normalize_identifier


def _names(values: list[str] | None) -> list[str] | None:
    if values is None:
        return None
    cleaned = [normalize_identifier(value) for value in values]
    return list(dict.fromkeys(name for name in cleaned if name))


class AdmissionPolicy(Input):
    min_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    store_inferred: bool | None = None
    allowed_predicates: list[str] | None = Field(default=None, max_length=1000)
    blocked_predicates: list[str] = Field(default_factory=list, max_length=1000)
    allow_new_predicates: bool = True
    max_claims_per_episode: int | None = Field(default=None, ge=0, le=10_000)

    @field_validator("allowed_predicates", "blocked_predicates", mode="after")
    @classmethod
    def _normalize(cls, values: list[str] | None) -> list[str] | None:
        return _names(values)

    def rejects(
        self, predicate: str, confidence: float, origin: ClaimOrigin, *, default_min: float, default_inferred: bool
    ) -> str | None:
        if predicate in self.blocked_predicates:
            return f"predicate {predicate!r} is blocked by the project policy"
        if self.allowed_predicates is not None and predicate not in self.allowed_predicates:
            return f"predicate {predicate!r} is not in the project policy's allowed list"
        if origin is ClaimOrigin.INFERRED and not (
            self.store_inferred if self.store_inferred is not None else default_inferred
        ):
            return "inferred claims are not stored under the project policy"
        floor = self.min_confidence if self.min_confidence is not None else default_min
        if confidence < floor:
            return f"confidence {confidence:.2f} is below the policy minimum {floor:.2f}"
        return None


class PolicyView(Model):
    version: int
    policy: AdmissionPolicy
    actor: str | None
    created_at: datetime | None
