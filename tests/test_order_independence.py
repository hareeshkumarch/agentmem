from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from agentmem_server.domain.enums import Cardinality, EpisodeKind, FactStatus
from agentmem_server.domain.inputs import CorrectionInput, ObjectInput, RetractionInput
from agentmem_server.domain.models import TimeFilter
from agentmem_server.services.writes import WriteService
from agentmem_server.store.log import WriteContext
from agentmem_server.store.scopes import ensure_project
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from .helpers import USER, current, remember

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


def modelled_at(claims: list[tuple[int, str, bool]], day: float) -> list[str]:
    started = [claim for claim in claims if not claim[2] and claim[0] <= day]
    if not started:
        return []
    start, value, _ = max(started)
    ended = any(ending and held == value and start < when <= day for when, held, ending in claims)
    return [] if ended else [value]


@settings(max_examples=80, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(claims=claims_with_endings, order=st.randoms(use_true_random=False))
def test_values_and_endings_match_a_reference_timeline(runtime, claims, order):
    arrival = list(claims)
    order.shuffle(arrival)
    probes = sorted({day for day, _, _ in claims} | {day + 0.5 for day, _, _ in claims} | {min(claims)[0] - 0.5})
    held = history_after(runtime, arrival, probes)
    assert held == [modelled_at(claims, probe) for probe in probes], arrival


DISTINCT = ["alpha", "beta", "gamma", "delta", "epsilon"]


@st.composite
def claims_with_one_retraction(draw):
    values = draw(st.lists(st.sampled_from(DISTINCT), min_size=1, max_size=4, unique=True))
    ending_count = draw(st.integers(min_value=0, max_value=3))
    days = draw(
        st.lists(
            st.integers(min_value=0, max_value=60),
            min_size=len(values) + ending_count,
            max_size=len(values) + ending_count,
            unique=True,
        )
    )
    claims = [(days[index], value, False) for index, value in enumerate(values)]
    claims += [(days[len(values) + index], draw(st.sampled_from(values)), True) for index in range(ending_count)]
    return claims, draw(st.integers(min_value=0, max_value=len(claims) - 1))


@settings(max_examples=80, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(drawn=claims_with_one_retraction(), order=st.randoms(use_true_random=False))
def test_retracting_any_claim_matches_a_reference_timeline_without_it(runtime, drawn, order):
    claims, pick = drawn
    with runtime.db.transaction(system=True) as conn:
        project = ensure_project(conn, "order-" + uuid.uuid4().hex)
    arrival = list(claims)
    order.shuffle(arrival)
    stored = {}
    for day, value, ended in arrival:
        result = remember(
            runtime,
            project,
            "home",
            value=value,
            start=BASE + timedelta(days=day),
            cardinality=Cardinality.ONE,
            negate=ended,
        )
        stored[(day, value, ended)] = result.changes[0].result_fact_id
    retracted = claims[pick]
    WriteService(runtime).retract(project, USER, stored[retracted], RetractionInput(), WriteContext())
    remaining = [claim for claim in claims if claim != retracted]
    probes = sorted({day for day, _, _ in claims} | {day + 0.5 for day, _, _ in claims} | {min(claims)[0] - 0.5})
    held = [
        sorted(
            fact.object.display
            for fact in current(runtime, project, "home", TimeFilter(as_of=BASE + timedelta(days=probe)))
            if fact.status is FactStatus.ASSERTED
        )
        for probe in probes
    ]
    assert held == [modelled_at(remaining, probe) for probe in probes], (arrival, retracted)


TRUSTED = [EpisodeKind.USER_MESSAGE, EpisodeKind.AGENT_MESSAGE]

claims_with_trust = st.lists(
    st.tuples(st.integers(min_value=0, max_value=60), st.sampled_from(DISTINCT), st.sampled_from(TRUSTED)),
    min_size=1,
    max_size=5,
    unique_by=(lambda claim: claim[0], lambda claim: claim[1]),
)


def trusted_at(runtime, claims: list[tuple[int, str, EpisodeKind]], day: float) -> list[str]:
    holder: tuple[str, int] | None = None
    for start, value, kind in sorted(claims):
        if start > day:
            break
        trust = runtime.trust_for(kind)
        if holder is None or trust >= holder[1]:
            holder = (value, trust)
    return [holder[0]] if holder is not None else []


@settings(max_examples=80, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(claims=claims_with_trust, order=st.randoms(use_true_random=False))
def test_trust_gives_the_same_history_in_any_arrival_order(runtime, claims, order):
    with runtime.db.transaction(system=True) as conn:
        project = ensure_project(conn, "order-" + uuid.uuid4().hex)
    arrival = list(claims)
    order.shuffle(arrival)
    for day, value, kind in arrival:
        remember(
            runtime,
            project,
            "home",
            value=value,
            start=BASE + timedelta(days=day),
            cardinality=Cardinality.ONE,
            source_kind=kind,
        )
    probes = sorted({day for day, _, _ in claims} | {day + 0.5 for day, _, _ in claims} | {min(claims)[0] - 0.5})
    held = [
        sorted(
            fact.object.display
            for fact in current(runtime, project, "home", TimeFilter(as_of=BASE + timedelta(days=probe)))
            if fact.status is FactStatus.ASSERTED
        )
        for probe in probes
    ]
    assert held == [trusted_at(runtime, claims, probe) for probe in probes], arrival


@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(claims=claims_with_trust, order=st.randoms(use_true_random=False), pick=st.integers(min_value=0, max_value=10))
def test_retracting_under_mixed_trust_matches_the_timeline_without_that_claim(runtime, claims, order, pick):
    with runtime.db.transaction(system=True) as conn:
        project = ensure_project(conn, "order-" + uuid.uuid4().hex)
    arrival = list(claims)
    order.shuffle(arrival)
    stored = {}
    for day, value, kind in arrival:
        result = remember(
            runtime,
            project,
            "home",
            value=value,
            start=BASE + timedelta(days=day),
            cardinality=Cardinality.ONE,
            source_kind=kind,
        )
        stored[(day, value, kind)] = result.changes[0].result_fact_id
    retracted = claims[pick % len(claims)]
    WriteService(runtime).retract(project, USER, stored[retracted], RetractionInput(), WriteContext())
    remaining = [claim for claim in claims if claim != retracted]
    probes = sorted({day for day, _, _ in claims} | {day + 0.5 for day, _, _ in claims} | {min(claims)[0] - 0.5})
    held = [
        sorted(
            fact.object.display
            for fact in current(runtime, project, "home", TimeFilter(as_of=BASE + timedelta(days=probe)))
            if fact.status is FactStatus.ASSERTED
        )
        for probe in probes
    ]
    assert held == [trusted_at(runtime, remaining, probe) for probe in probes], (arrival, retracted)


def many_at(claims: list[tuple[int, str, bool]], day: float) -> list[str]:
    values = {value for _, value, _ in claims}
    return sorted(
        value for value in values if modelled_at([claim for claim in claims if claim[1] == value], day) == [value]
    )


@settings(max_examples=80, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(claims=claims_with_endings, order=st.randoms(use_true_random=False))
def test_many_valued_values_and_endings_match_a_reference_timeline(runtime, claims, order):
    with runtime.db.transaction(system=True) as conn:
        project = ensure_project(conn, "order-" + uuid.uuid4().hex)
    arrival = list(claims)
    order.shuffle(arrival)
    for day, value, ended in arrival:
        remember(
            runtime,
            project,
            "hobby",
            value=value,
            start=BASE + timedelta(days=day),
            cardinality=Cardinality.MANY,
            negate=ended,
        )
    probes = sorted({day for day, _, _ in claims} | {day + 0.5 for day, _, _ in claims} | {min(claims)[0] - 0.5})
    held = [
        sorted(
            fact.object.display
            for fact in current(runtime, project, "hobby", TimeFilter(as_of=BASE + timedelta(days=probe)))
            if fact.status is FactStatus.ASSERTED
        )
        for probe in probes
    ]
    assert held == [many_at(claims, probe) for probe in probes], arrival


@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(claims=claims_with_endings, order=st.randoms(use_true_random=False), pick=st.integers(min_value=0, max_value=10))
def test_many_valued_retraction_matches_the_timeline_without_that_claim(runtime, claims, order, pick):
    with runtime.db.transaction(system=True) as conn:
        project = ensure_project(conn, "order-" + uuid.uuid4().hex)
    arrival = list(claims)
    order.shuffle(arrival)
    stored = {}
    for day, value, ended in arrival:
        result = remember(
            runtime,
            project,
            "hobby",
            value=value,
            start=BASE + timedelta(days=day),
            cardinality=Cardinality.MANY,
            negate=ended,
        )
        stored[(day, value, ended)] = result.changes[0].result_fact_id
    retracted = claims[pick % len(claims)]
    if stored[retracted] is None:
        return
    WriteService(runtime).retract(project, USER, stored[retracted], RetractionInput(), WriteContext())
    remaining = [claim for claim in claims if claim != retracted]
    probes = sorted({day for day, _, _ in claims} | {day + 0.5 for day, _, _ in claims} | {min(claims)[0] - 0.5})
    held = [
        sorted(
            fact.object.display
            for fact in current(runtime, project, "hobby", TimeFilter(as_of=BASE + timedelta(days=probe)))
            if fact.status is FactStatus.ASSERTED
        )
        for probe in probes
    ]
    assert held == [many_at(remaining, probe) for probe in probes], (arrival, retracted)


@settings(max_examples=80, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(drawn=claims_with_one_retraction(), order=st.randoms(use_true_random=False))
def test_correcting_a_value_keeps_its_period_and_changes_only_the_value(runtime, drawn, order):
    claims, pick = drawn
    with runtime.db.transaction(system=True) as conn:
        project = ensure_project(conn, "order-" + uuid.uuid4().hex)
    arrival = list(claims)
    order.shuffle(arrival)
    stored = {}
    for day, value, ended in arrival:
        result = remember(
            runtime,
            project,
            "home",
            value=value,
            start=BASE + timedelta(days=day),
            cardinality=Cardinality.ONE,
            negate=ended,
        )
        stored[(day, value, ended)] = result.changes[0].result_fact_id
    target = claims[pick]
    if target[2]:
        return
    WriteService(runtime).correct(
        project, USER, stored[target], CorrectionInput(object=ObjectInput(value="omega")), WriteContext()
    )
    probes = sorted({day for day, _, _ in claims} | {day + 0.5 for day, _, _ in claims} | {min(claims)[0] - 0.5})
    held = [
        sorted(
            fact.object.display
            for fact in current(runtime, project, "home", TimeFilter(as_of=BASE + timedelta(days=probe)))
            if fact.status is FactStatus.ASSERTED
        )
        for probe in probes
    ]
    expected = [["omega" if value == target[1] else value for value in modelled_at(claims, probe)] for probe in probes]
    assert held == expected, (arrival, target)
