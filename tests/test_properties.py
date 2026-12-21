from __future__ import annotations

import itertools
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest
from agentmem_server.domain.enums import Cardinality, EpisodeKind, EraseTargetKind, FactStatus
from agentmem_server.domain.erasure import EraseRequest
from agentmem_server.domain.errors import ErasedContentError
from agentmem_server.domain.inputs import RetractionInput
from agentmem_server.domain.models import TimeFilter
from agentmem_server.services.erase import EraseService
from agentmem_server.services.writes import WriteService
from agentmem_server.store.log import WriteContext
from agentmem_server.store.scopes import ensure_project
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from .helpers import USER, current, db_now, remember

BASE = datetime(2026, 1, 1, tzinfo=UTC)
VALUES = ["alpha", "beta", "gamma", "delta"]
KINDS = [EpisodeKind.MANUAL, EpisodeKind.USER_MESSAGE, EpisodeKind.AGENT_MESSAGE]
APPLIED_RULES = {"add", "supersede", "backfill", "override"}


@dataclass(frozen=True)
class Assert:
    value: str
    day: int | None
    kind: EpisodeKind


@dataclass(frozen=True)
class Negate:
    value: str | None
    day: int | None


@dataclass(frozen=True)
class RetractOne:
    pick: int


@dataclass(frozen=True)
class EraseOne:
    pick: int


days = st.one_of(st.none(), st.integers(min_value=-400, max_value=300))
operations = st.lists(
    st.one_of(
        st.builds(Assert, st.sampled_from(VALUES), days, st.sampled_from(KINDS)),
        st.builds(Negate, st.one_of(st.none(), st.sampled_from(VALUES)), days),
        st.builds(RetractOne, st.integers(min_value=0, max_value=50)),
        st.builds(EraseOne, st.integers(min_value=0, max_value=50)),
    ),
    min_size=1,
    max_size=14,
)


def _at(day: int | None) -> datetime | None:
    return None if day is None else BASE + timedelta(days=day)


def _snapshot(runtime, project, time: TimeFilter) -> set[tuple[object, ...]]:
    return {
        (fact.id, fact.object.display, fact.valid_from, fact.valid_to, fact.status)
        for fact in current(runtime, project, "home", time)
    }


def _assert_no_overlap(facts) -> None:
    asserted = sorted(
        (fact for fact in facts if fact.status is FactStatus.ASSERTED),
        key=lambda fact: fact.valid_from or datetime.min.replace(tzinfo=UTC),
    )
    for left, right in itertools.pairwise(asserted):
        assert left.valid_to is not None, "an open-ended value is followed by another value"
        assert right.valid_from is not None and left.valid_to <= right.valid_from


@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(ops=operations)
def test_random_histories_keep_bitemporal_invariants(runtime, ops):
    with runtime.db.transaction(system=True) as conn:
        project = ensure_project(conn, "prop-" + uuid.uuid4().hex)
    writes = WriteService(runtime)
    erase = EraseService(runtime)
    snapshots: list[tuple[datetime, set[tuple[object, ...]]]] = []
    erased: set[object] = set()
    fenced: set[str] = set()
    for op in ops:
        history = current(runtime, project, "home", TimeFilter(include_history=True))
        if isinstance(op, Assert | Negate) and op.value in fenced:
            with pytest.raises(ErasedContentError):
                remember(
                    runtime,
                    project,
                    "home",
                    value=op.value,
                    start=_at(op.day),
                    cardinality=Cardinality.ONE,
                    negate=isinstance(op, Negate),
                )
        elif isinstance(op, Assert):
            result = remember(
                runtime,
                project,
                "home",
                value=op.value,
                start=_at(op.day),
                cardinality=Cardinality.ONE,
                source_kind=op.kind,
            )
            change = result.changes[0]
            if change.rule in APPLIED_RULES:
                inserted = next(fact for fact in result.facts if fact.id == change.result_fact_id)
                probe = inserted.valid_from or db_now(runtime)
                if inserted.valid_to is None or probe < inserted.valid_to:
                    values = {
                        fact.object.display
                        for fact in current(runtime, project, "home", TimeFilter(as_of=probe))
                        if fact.status is FactStatus.ASSERTED
                    }
                    assert values == {op.value}
        elif isinstance(op, Negate):
            if not history and op.value is None:
                continue
            remember(
                runtime,
                project,
                "home",
                value=op.value,
                start=_at(op.day),
                cardinality=Cardinality.ONE,
                negate=True,
            )
        elif isinstance(op, RetractOne):
            live = [fact for fact in history if fact.status is not FactStatus.RETRACTED]
            if not live:
                continue
            target = live[op.pick % len(live)]
            writes.retract(project, USER, target.id, RetractionInput(), WriteContext())
            after = current(runtime, project, "home", TimeFilter(include_history=True))
            assert target.lineage_id not in {fact.lineage_id for fact in after}
        else:
            if not history:
                continue
            target = history[op.pick % len(history)]
            fenced.add(target.object.display)
            report = erase.erase(
                project, USER, EraseRequest(target=EraseTargetKind.FACT, fact_id=target.id), WriteContext()
            )
            assert not report.leftover_rows
            with runtime.db.connection(system=True) as conn:
                rows = conn.execute("SELECT id FROM facts WHERE lineage_id = %s", (target.lineage_id,)).fetchall()
                conn.rollback()
            assert rows == []
            with runtime.db.connection(system=True) as conn:
                gone = conn.execute(
                    "SELECT target_id FROM tombstones WHERE lineage_id = %s", (target.lineage_id,)
                ).fetchall()
                conn.rollback()
            erased.update(row["target_id"] for row in gone)
        all_rows = current(runtime, project, "home", TimeFilter(include_history=True))
        _assert_no_overlap(all_rows)
        assert all(fact.status is not FactStatus.RETRACTED for fact in all_rows)
        snapshots.append((db_now(runtime), _snapshot(runtime, project, TimeFilter(include_history=True))))
    for moment, expected in snapshots:
        recalled = _snapshot(runtime, project, TimeFilter(known_at=moment, include_history=True))
        surviving = {row for row in expected if row[0] not in erased}
        assert recalled == surviving
