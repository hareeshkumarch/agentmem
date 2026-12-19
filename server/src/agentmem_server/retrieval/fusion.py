from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID


@dataclass
class FusedCandidate:
    fact_id: UUID
    rrf: float = 0.0
    matched_by: list[str] = field(default_factory=list)
    score: float = 0.0


def reciprocal_rank_fusion(ranked_lists: Mapping[str, Sequence[UUID]], k: int) -> dict[UUID, FusedCandidate]:
    if k <= 0:
        raise ValueError("rrf k must be positive")
    fused: dict[UUID, FusedCandidate] = {}
    for source, ranked in ranked_lists.items():
        seen: set[UUID] = set()
        for rank, fact_id in enumerate(ranked, start=1):
            if fact_id in seen:
                continue
            seen.add(fact_id)
            candidate = fused.setdefault(fact_id, FusedCandidate(fact_id))
            candidate.rrf += 1.0 / (k + rank)
            candidate.matched_by.append(source)
    return fused


def recency_factor(confirmed_at: datetime, reference: datetime, half_life_days: float) -> float:
    if half_life_days <= 0:
        raise ValueError("half life must be positive")
    age_days = max((reference - confirmed_at).total_seconds(), 0.0) / 86_400.0
    return math.pow(0.5, age_days / half_life_days)
