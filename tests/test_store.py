from __future__ import annotations

from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from agentmem_server.domain.enums import Cardinality, DisplayStatus, EpisodeKind, FactStatus
from agentmem_server.domain.errors import ConflictError, NotFoundError, ValidationFailedError
from agentmem_server.domain.inputs import CorrectionInput, ObjectInput, PredicateInput, PredicatePatch, RetractionInput
from agentmem_server.domain.models import ScopeRef, TimeFilter
from agentmem_server.services.predicates import PredicateService
from agentmem_server.services.writes import WriteService
from agentmem_server.store.log import WriteContext

from .helpers import USER, current, db_now, displays, remember

DEC2 = datetime(2026, 12, 2, tzinfo=UTC)
NOV1 = datetime(2026, 11, 1, tzinfo=UTC)


def test_move_answers_now_and_past(runtime, project):
    remember(runtime, project, "lives_in", "Pune")
    result = remember(runtime, project, "lives_in", "Hyderabad", start=DEC2)
    assert result.changes[0].rule == "supersede"
    assert displays(current(runtime, project, "lives_in")) == ["Hyderabad"]
    assert displays(current(runtime, project, "lives_in", TimeFilter(as_of=NOV1))) == ["Pune"]


def test_known_at_shows_old_belief(runtime, project):
    remember(runtime, project, "lives_in", "Pune")
    before = db_now(runtime)
    remember(runtime, project, "lives_in", "Hyderabad", start=DEC2)
    assert displays(current(runtime, project, "lives_in", TimeFilter(known_at=before, as_of=datetime.now(UTC)))) == [
        "Pune"
    ]
    assert displays(current(runtime, project, "lives_in")) == ["Hyderabad"]


def test_history_rows_are_never_rewritten(runtime, project):
    remember(runtime, project, "lives_in", "Pune")
    remember(runtime, project, "lives_in", "Hyderabad", start=DEC2)
    history = current(runtime, project, "lives_in", TimeFilter(include_history=True))
    statuses = sorted((fact.object.display, fact.display_status.value) for fact in history)
    assert statuses == [("Hyderabad", "active"), ("Pune", "superseded")]
    pune = next(fact for fact in history if fact.object.display == "Pune")
    assert pune.valid_to == DEC2


def test_entity_names_resolve_to_one_entity(runtime, project):
    remember(runtime, project, "lives_in", "Hyderabad", start=DEC2)
    result = remember(runtime, project, "lives_in", "hyderabad", subject="hareesh")
    assert result.changes[0].rule == "reinforce"
    facts = current(runtime, project, "lives_in")
    assert len(facts) == 1 and facts[0].reinforcement_count == 1


def test_statement_uses_canonical_names(runtime, project):
    remember(runtime, project, "lives_in", "Pune")
    result = remember(runtime, project, "lives_in", "hyderabad", subject="HAREESH", start=DEC2)
    inserted = next(fact for fact in result.facts if fact.object.display.casefold() == "hyderabad")
    assert inserted.statement.startswith("Hareesh ")


def test_backfill_keeps_current_value(runtime, project):
    remember(runtime, project, "lives_in", "Hyderabad", start=DEC2)
    result = remember(runtime, project, "lives_in", "Chennai", start=datetime(2024, 1, 1, tzinfo=UTC))
    assert result.changes[0].rule == "backfill"
    assert displays(current(runtime, project, "lives_in")) == ["Hyderabad"]
    assert displays(current(runtime, project, "lives_in", TimeFilter(as_of=datetime(2025, 1, 1, tzinfo=UTC)))) == [
        "Chennai"
    ]


def test_lower_trust_is_held_as_contested(runtime, project):
    remember(runtime, project, "lives_in", "Pune")
    result = remember(runtime, project, "lives_in", "Delhi", source_kind=EpisodeKind.AGENT_MESSAGE)
    assert result.changes[0].rule == "hold"
    facts = current(runtime, project, "lives_in")
    assert sorted((fact.object.display, fact.status) for fact in facts) == [
        ("Delhi", FactStatus.CONTESTED),
        ("Pune", FactStatus.ASSERTED),
    ]


def test_negation_closes_fact(runtime, project):
    remember(runtime, project, "works_at", "Acme")
    result = remember(runtime, project, "works_at", "Acme", negate=True)
    assert result.changes[0].rule == "close"
    assert current(runtime, project, "works_at") == []
    ended = current(runtime, project, "works_at", TimeFilter(include_history=True))
    assert [fact.display_status for fact in ended] == [DisplayStatus.ENDED]


def test_many_valued_facts_accumulate(runtime, project):
    remember(runtime, project, "speaks", "Telugu", cardinality=Cardinality.MANY)
    remember(runtime, project, "speaks", "English", cardinality=Cardinality.MANY)
    assert displays(current(runtime, project, "speaks")) == ["English", "Telugu"]


def test_scalar_values_and_types(runtime, project):
    remember(runtime, project, "age", value=27)
    remember(runtime, project, "vegetarian", value=True)
    age = current(runtime, project, "age")[0]
    assert age.object.value == 27.0 and age.object.display == "27"
    assert current(runtime, project, "vegetarian")[0].object.display == "yes"


def test_unknown_predicate_needs_cardinality(runtime, project):
    with pytest.raises(ValidationFailedError):
        remember(runtime, project, "favourite_colour", value="blue", cardinality=None)


def test_cardinality_conflict_is_rejected(runtime, project):
    remember(runtime, project, "lives_in", "Pune")
    with pytest.raises(ConflictError):
        remember(runtime, project, "lives_in", "Delhi", cardinality=Cardinality.MANY)


def test_correction_retracts_and_replaces(runtime, project):
    first = remember(runtime, project, "lives_in", "Pune")
    fact_id = first.changes[0].result_fact_id
    assert fact_id is not None
    result = WriteService(runtime).correct(
        project, USER, fact_id, CorrectionInput(object=ObjectInput(entity="Hyderabad")), WriteContext()
    )
    assert result.changes[0].rule == "correct"
    assert displays(current(runtime, project, "lives_in")) == ["Hyderabad"]
    history = current(runtime, project, "lives_in", TimeFilter(include_history=True))
    assert all(fact.object.display != "Pune" for fact in history)


def test_retraction_removes_from_current_view(runtime, project):
    first = remember(runtime, project, "employer", "Globex")
    fact_id = first.changes[0].result_fact_id
    assert fact_id is not None
    WriteService(runtime).retract(project, USER, fact_id, RetractionInput(reason="wrong"), WriteContext())
    assert current(runtime, project, "employer") == []
    with pytest.raises(ConflictError):
        WriteService(runtime).retract(project, USER, fact_id, RetractionInput(), WriteContext())


def test_scope_isolation_between_sibling_agents(runtime, project):
    agent_a = ScopeRef(user="hareesh", agent="a")
    agent_b = ScopeRef(user="hareesh", agent="b")
    remember(runtime, project, "secret", value="alpha", scope=agent_a)
    remember(runtime, project, "lives_in", "Pune", scope=USER)
    assert displays(current(runtime, project, "secret", scope=agent_a)) == ["alpha"]
    assert current(runtime, project, "secret", scope=agent_b) == []
    assert displays(current(runtime, project, "lives_in", scope=agent_b)) == ["Pune"]
    assert current(runtime, project, "secret", scope=USER) == []


def test_fact_from_other_scope_cannot_be_corrected(runtime, project):
    first = remember(runtime, project, "secret", value="alpha", scope=ScopeRef(user="hareesh", agent="a"))
    fact_id = first.changes[0].result_fact_id
    assert fact_id is not None
    with pytest.raises(NotFoundError):
        WriteService(runtime).correct(
            project,
            ScopeRef(user="hareesh", agent="b"),
            fact_id,
            CorrectionInput(object=ObjectInput(value="beta")),
            WriteContext(),
        )


def test_database_rejects_overlapping_current_values(runtime, project):
    remember(runtime, project, "lives_in", "Pune")
    with runtime.db.connection(project.id) as conn:
        row = conn.execute(
            "SELECT * FROM facts WHERE project_id = %s AND superseded_at IS NULL", (project.id,)
        ).fetchone()
        assert row is not None
        with pytest.raises(psycopg.errors.ExclusionViolation):
            conn.execute(
                "INSERT INTO facts (lineage_id, project_id, scope_id, subject_id, predicate, cardinality, "
                "object_value, value_type, statement, confidence, trust, status, valid_from_precision) "
                "VALUES (gen_random_uuid(), %s, %s, %s, 'lives_in', 'one', '\"x\"', 'string', 'x', 1, 1, 'asserted', "
                "'unknown')",
                (project.id, row["scope_id"], row["subject_id"]),
            )
        conn.rollback()


def test_predicate_cardinality_change_is_checked(runtime, project):
    PredicateService(runtime).register(
        project, PredicateInput(name="Hobby", cardinality=Cardinality.MANY), WriteContext()
    )
    remember(runtime, project, "hobby", value="chess", cardinality=None)
    remember(runtime, project, "hobby", value="cricket", cardinality=None)
    with pytest.raises(ConflictError):
        PredicateService(runtime).update(project, "hobby", PredicatePatch(cardinality=Cardinality.ONE), WriteContext())
    view = PredicateService(runtime).update(project, "hobby", PredicatePatch(ttl_seconds=3600), WriteContext())
    assert view.cardinality is Cardinality.MANY and view.ttl_seconds == 3600


def test_operations_log_names_the_rule(runtime, project):
    ctx = WriteContext(actor="test", run_id="run-1", step=3)
    remember(runtime, project, "lives_in", "Pune", ctx=ctx)
    remember(runtime, project, "lives_in", "Hyderabad", start=DEC2, ctx=ctx)
    with runtime.db.connection(project.id) as conn:
        rules = [
            row["rule"]
            for row in conn.execute(
                "SELECT rule FROM operations WHERE project_id = %s AND run_id = 'run-1' AND step = 3 ORDER BY seq",
                (project.id,),
            ).fetchall()
        ]
        conn.rollback()
    assert "supersede: lives_in is single-valued" in rules
    assert any(rule.startswith("add:") for rule in rules)


def test_naive_timestamps_are_rejected(runtime, project):
    with pytest.raises(ValidationFailedError):
        remember(runtime, project, "lives_in", "Pune", start=datetime(2026, 1, 1) + timedelta(0))
