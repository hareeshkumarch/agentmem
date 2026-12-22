from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from agentmem_server.domain.enums import DisplayStatus, ValueType
from agentmem_server.domain.models import FactView, SourceView
from agentmem_server.domain.values import display_value
from agentmem_server.retrieval.tokens import TokenCounter


@dataclass(frozen=True)
class PackedContext:
    text: str
    tokens: int
    fact_ids: list[UUID]
    omitted: int


def _date(value: datetime) -> str:
    return value.date().isoformat()


def _change_note(previous: dict[str, Any] | None, fact: FactView, reference: datetime, window_days: float) -> str:
    if previous is None or fact.valid_from is None:
        return ""
    if (reference - fact.valid_from).total_seconds() > window_days * 86_400.0:
        return ""
    value_type = ValueType(previous["value_type"])
    shown = (
        previous["object_name"]
        if value_type is ValueType.ENTITY
        else display_value(value_type, previous["object_value"])
    )
    return f"; changed from {shown} on {_date(fact.valid_from)}"


def fact_line(
    fact: FactView,
    sources: Sequence[SourceView],
    previous: dict[str, Any] | None,
    reference: datetime,
    window_days: float,
) -> str:
    details: list[str] = []
    if fact.valid_from is not None:
        details.append(f"since {_date(fact.valid_from)}")
    if fact.valid_to is not None:
        details.append(f"until {_date(fact.valid_to)}")
    kinds = sorted({source.kind.value for source in sources})
    if kinds:
        details.append("source: " + ", ".join(kinds))
    if fact.display_status is DisplayStatus.CONTESTED:
        details.append("disputed: memory holds a different value for this")
    detail = "; ".join(details)
    note = _change_note(previous, fact, reference, window_days)
    suffix = f" ({detail}{note})" if detail or note else ""
    return f"- {fact.statement}{suffix}"


def pack(
    facts: Sequence[FactView],
    lines: dict[UUID, str],
    *,
    header: str,
    budget: int,
    counter: TokenCounter,
) -> PackedContext:
    chosen: list[FactView] = []
    seen: set[UUID] = set()
    bound = counter.count(header)
    for fact in facts:
        extra = counter.count(lines[fact.id]) + 1
        if fact.subject.id not in seen:
            extra += counter.count(f"\n{fact.subject.name}:") + 1
        trial = [*chosen, fact]
        if bound + extra <= budget or counter.count(render(header, trial, lines)) <= budget:
            chosen = trial
            seen.add(fact.subject.id)
            bound += extra
    while chosen and counter.count(render(header, chosen, lines)) > budget:
        chosen.pop()
    text = render(header, chosen, lines) if chosen else ""
    return PackedContext(
        text=text,
        tokens=counter.count(text) if text else 0,
        fact_ids=[fact.id for fact in chosen],
        omitted=len(facts) - len(chosen),
    )


def render(header: str, facts: Sequence[FactView], lines: dict[UUID, str]) -> str:
    groups: dict[UUID, list[FactView]] = {}
    names: dict[UUID, str] = {}
    for fact in facts:
        groups.setdefault(fact.subject.id, []).append(fact)
        names[fact.subject.id] = fact.subject.name
    blocks = [header]
    for subject_id, members in groups.items():
        blocks.append(f"\n{names[subject_id]}:")
        blocks.extend(lines[fact.id] for fact in members)
    return "\n".join(blocks)
