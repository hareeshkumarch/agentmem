from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from agentmem_server.domain.enums import Cardinality, FactStatus
from agentmem_server.domain.models import TimeFilter
from agentmem_server.store.scopes import ensure_project
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from .helpers import current, remember

BASE = datetime(2026, 1, 1, tzinfo=UTC)
VALUES = ["alpha", "beta", "gamma"]

dated_claims = st.lists(
    st.tuples(st.integers(min_value=0, max_value=60), st.sampled_from(VALUES)),
    min_size=1,
    max_size=7,
    unique_by=lambda claim: claim[0],
)


def expected_at(claims: list[tuple[int, str]], day: float) -> str | None:
    started = [claim for claim in claims if claim[0] <= day]
    return max(started)[1] if started else None


@settings(max_examples=80, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(claims=dated_claims, order=st.randoms(use_true_random=False))
def test_dated_values_give_the_same_history_in_any_arrival_order(runtime, claims, order):
    with runtime.db.transaction(system=True) as conn:
        project = ensure_project(conn, "order-" + uuid.uuid4().hex)
    arrival = list(claims)
    order.shuffle(arrival)
    for day, value in arrival:
        remember(runtime, project, "home", value=value, start=BASE + timedelta(days=day), cardinality=Cardinality.ONE)
    probes = sorted({day for day, _ in claims} | {day + 0.5 for day, _ in claims} | {min(claims)[0] - 0.5})
    for probe in probes:
        moment = BASE + timedelta(days=probe)
        held = sorted(
            fact.object.display
            for fact in current(runtime, project, "home", TimeFilter(as_of=moment))
            if fact.status is FactStatus.ASSERTED
        )
        wanted = expected_at(claims, probe)
        assert held == ([wanted] if wanted is not None else []), (arrival, probe)


claims_with_endings = st.lists(
    st.tuples(st.integers(min_value=0, max_value=60), st.sampled_from(VALUES), st.booleans()),
    min_size=1,
    max_size=6,
    unique_by=lambda claim: claim[0],
)


def history_after(runtime, arrival: list[tuple[int, str, bool]], probes: list[float]) -> list[list[str]]:
    with runtime.db.transaction(system=True) as conn:
        project = ensure_project(conn, "order-" + uuid.uuid4().hex)
    for day, value, ended in arrival:
        remember(
            runtime,
            project,
            "home",
            value=value,
            start=BASE + timedelta(days=day),
            cardinality=Cardinality.ONE,
            negate=ended,
        )
    return [
        sorted(
            fact.object.display
            for fact in current(runtime, project, "home", TimeFilter(as_of=BASE + timedelta(days=probe)))
            if fact.status is FactStatus.ASSERTED
        )
        for probe in probes
    ]


@settings(max_examples=80, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(claims=claims_with_endings, first=st.randoms(use_true_random=False), second=st.randoms(use_true_random=False))
def test_endings_give_the_same_history_in_any_arrival_order(runtime, claims, first, second):
    one, two = list(claims), list(claims)
    first.shuffle(one)
    second.shuffle(two)
    probes = sorted({day for day, _, _ in claims} | {day + 0.5 for day, _, _ in claims} | {min(claims)[0] - 0.5})
    assert history_after(runtime, one, probes) == history_after(runtime, two, probes), (one, two)
