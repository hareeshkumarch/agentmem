from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from agentmem import AgentMemError, Memory
from fastapi.testclient import TestClient

DAY = timedelta(days=1)
START = datetime(2026, 1, 1, tzinfo=UTC)


def _held(memory: Memory, predicate: str, **time: datetime) -> list[str]:
    return sorted(fact.object.display for fact in memory.facts(predicate=predicate, **time))


def _asserted(memory: Memory, predicate: str) -> list[str]:
    return sorted(fact.object.display for fact in memory.facts(predicate=predicate) if fact.status == "asserted")


def _disputed(memory: Memory, predicate: str) -> list[str]:
    return sorted(fact.object.display for fact in memory.facts(predicate=predicate) if fact.status == "contested")


def _rule(result: object) -> str:
    return result.changes[0].rule  # type: ignore[attr-defined]


def _code(action: object) -> tuple[str, int]:
    with pytest.raises(AgentMemError) as caught:
        action()  # type: ignore[operator]
    return caught.value.code, caught.value.status_code


def test_a_first_fact_is_added_and_current(memory: Memory):
    result = memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one")
    assert _rule(result) == "add"
    assert _held(memory, "lives_in") == ["Pune"]


def test_saying_the_same_thing_again_reinforces_one_fact(memory: Memory):
    memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one", confidence=0.6)
    again = memory.remember_fact("Hareesh", "lives_in", entity="pune", cardinality="one", confidence=0.6)
    assert _rule(again) == "reinforce"
    [fact] = memory.facts(predicate="lives_in")
    assert fact.reinforcement_count >= 1
    assert fact.confidence > 0.6


def test_a_new_single_value_supersedes_the_old_one(memory: Memory):
    memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one", valid_from=START)
    moved = memory.remember_fact("Hareesh", "lives_in", entity="Hyderabad", cardinality="one", valid_from=START + DAY)
    assert _rule(moved) == "supersede"
    assert _held(memory, "lives_in") == ["Hyderabad"]
    assert _held(memory, "lives_in", as_of=START + DAY / 2) == ["Pune"]


def test_the_old_value_keeps_its_end_in_history(memory: Memory):
    first = memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one", valid_from=START)
    memory.remember_fact("Hareesh", "lives_in", entity="Hyderabad", cardinality="one", valid_from=START + DAY)
    history = memory.history(first.facts[0].id)
    ends = [version.valid_to for version in history.versions]
    assert START + DAY in ends


def test_many_valued_facts_all_stay_current(memory: Memory):
    for language in ("Telugu", "English", "Tamil"):
        memory.remember_fact("Hareesh", "speaks", entity=language, cardinality="many")
    assert _held(memory, "speaks") == ["English", "Tamil", "Telugu"]


def test_a_repeated_many_valued_fact_does_not_duplicate(memory: Memory):
    memory.remember_fact("Hareesh", "speaks", entity="Telugu", cardinality="many")
    again = memory.remember_fact("Hareesh", "speaks", entity="TELUGU", cardinality="many")
    assert _rule(again) == "reinforce"
    assert _held(memory, "speaks") == ["Telugu"]


def test_numbers_booleans_and_text_keep_their_type(memory: Memory):
    memory.remember_fact("Hareesh", "age", value=27, cardinality="one")
    memory.remember_fact("Hareesh", "vegetarian", value=True, cardinality="one")
    memory.remember_fact("Hareesh", "nickname", value="Harry", cardinality="one")
    by_predicate = {fact.predicate: fact.object for fact in memory.facts()}
    assert by_predicate["age"].value_type == "number" and by_predicate["age"].value == 27
    assert by_predicate["vegetarian"].value_type == "boolean" and by_predicate["vegetarian"].value is True
    assert by_predicate["nickname"].value_type == "string" and by_predicate["nickname"].display == "Harry"


def test_a_number_change_supersedes(memory: Memory):
    memory.remember_fact("Hareesh", "age", value=27, cardinality="one", valid_from=START)
    memory.remember_fact("Hareesh", "age", value=28, cardinality="one", valid_from=START + DAY)
    assert [fact.object.value for fact in memory.facts(predicate="age")] == [28]


def test_retract_removes_the_fact_from_current_memory(memory: Memory):
    written = memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one")
    retracted = memory.retract(written.facts[0].id, reason="wrong city")
    assert _rule(retracted) == "retract"
    assert _held(memory, "lives_in") == []


def test_retract_keeps_the_fact_in_history(memory: Memory):
    written = memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one")
    memory.retract(written.facts[0].id, reason="wrong city")
    history = memory.history(written.facts[0].id)
    assert "retract" in {operation.kind for operation in history.operations}


def test_retracting_the_newer_value_brings_back_the_older_one(memory: Memory):
    memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one", valid_from=START)
    newer = memory.remember_fact("Hareesh", "lives_in", entity="Delhi", cardinality="one", valid_from=START + DAY)
    delhi = next(fact for fact in newer.facts if fact.object.display == "Delhi")
    memory.retract(delhi.id, reason="never moved")
    assert _held(memory, "lives_in") == ["Pune"]


def test_retracting_an_unknown_fact_is_not_found(memory: Memory):
    assert _code(lambda: memory.retract(uuid4())) == ("not_found", 404)


def test_retracting_twice_is_refused(memory: Memory):
    written = memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one")
    memory.retract(written.facts[0].id)
    assert _code(lambda: memory.retract(written.facts[0].id)) == ("conflict", 409)


def test_correct_replaces_the_value(memory: Memory):
    written = memory.remember_fact("Hareesh", "lives_in", entity="Pnue", cardinality="one")
    corrected = memory.correct(written.facts[0].id, entity="Pune")
    assert _rule(corrected) == "correct"
    assert _held(memory, "lives_in") == ["Pune"]


def test_a_corrected_value_was_never_true(memory: Memory):
    written = memory.remember_fact("Hareesh", "lives_in", entity="Pnue", cardinality="one", valid_from=START)
    memory.correct(written.facts[0].id, entity="Pune")
    assert _held(memory, "lives_in", as_of=START + DAY) == ["Pune"]


def test_correcting_an_unknown_fact_is_not_found(memory: Memory):
    assert _code(lambda: memory.correct(uuid4(), entity="Pune")) == ("not_found", 404)


def test_negating_the_current_value_closes_it(memory: Memory):
    memory.remember_fact("Hareesh", "works_at", entity="Acme", cardinality="one", valid_from=START)
    closed = memory.remember_fact(
        "Hareesh", "works_at", entity="Acme", cardinality="one", negate=True, valid_from=START + DAY
    )
    assert _rule(closed) == "close"
    assert _held(memory, "works_at") == []
    assert _held(memory, "works_at", as_of=START + DAY / 2) == ["Acme"]


def test_negating_a_value_never_held_changes_nothing(memory: Memory):
    memory.remember_fact("Hareesh", "works_at", entity="Acme", cardinality="one")
    result = memory.remember_fact("Hareesh", "works_at", entity="Globex", cardinality="one", negate=True)
    assert _rule(result) == "negate_unmatched"
    assert _held(memory, "works_at") == ["Acme"]


def test_an_older_dated_value_backfills_without_replacing_the_current_one(memory: Memory):
    memory.remember_fact("Hareesh", "lives_in", entity="Hyderabad", cardinality="one", valid_from=START)
    older = memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one", valid_from=START - 30 * DAY)
    assert _rule(older) == "backfill"
    assert _held(memory, "lives_in") == ["Hyderabad"]
    assert _held(memory, "lives_in", as_of=START - DAY) == ["Pune"]


def test_a_weaker_source_cannot_overturn_a_stronger_one(memory: Memory):
    memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one", source_kind="manual")
    weak = memory.remember_fact("Hareesh", "lives_in", entity="Delhi", cardinality="one", source_kind="agent_message")
    assert _rule(weak) == "hold"
    assert _asserted(memory, "lives_in") == ["Pune"]
    assert _disputed(memory, "lives_in") == ["Delhi"]


def test_a_stronger_source_overrides_a_weaker_one(memory: Memory):
    memory.remember_fact("Hareesh", "lives_in", entity="Delhi", cardinality="one", source_kind="agent_message")
    strong = memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one", source_kind="manual")
    assert _rule(strong) in {"supersede", "override"}
    assert _held(memory, "lives_in") == ["Pune"]


def test_an_inferred_fact_does_not_overturn_a_stated_one(memory: Memory):
    memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one", source_kind="user_message")
    guess = memory.remember_fact(
        "Hareesh", "lives_in", entity="Delhi", cardinality="one", source_kind="user_message", origin="inferred"
    )
    assert _rule(guess) == "hold"
    assert _asserted(memory, "lives_in") == ["Pune"]
    assert _disputed(memory, "lives_in") == ["Delhi"]


def test_confidence_outside_zero_to_one_is_refused(memory: Memory):
    for confidence in (-0.1, 1.5):
        code = _code(
            lambda confidence=confidence: memory.remember_fact(
                "Hareesh", "lives_in", entity="Pune", cardinality="one", confidence=confidence
            )
        )
        assert code == ("validation_failed", 422)


def test_predicate_names_are_normalised(memory: Memory):
    memory.remember_fact("Hareesh", "Lives In", entity="Pune", cardinality="one")
    assert [fact.predicate for fact in memory.facts()] == ["lives_in"]


def test_a_blank_predicate_is_refused(memory: Memory):
    code = _code(lambda: memory.remember_fact("Hareesh", "   ", entity="Pune", cardinality="one"))
    assert code == ("validation_failed", 422)


def test_an_undeclared_predicate_without_cardinality_is_refused(memory: Memory):
    code = _code(lambda: memory.remember_fact("Hareesh", "never_declared", entity="Pune"))
    assert code == ("validation_failed", 422)


def test_a_registered_predicate_keeps_its_cardinality(memory: Memory):
    memory.register_predicate("hobby", "many")
    memory.remember_fact("Hareesh", "hobby", entity="Chess")
    memory.remember_fact("Hareesh", "hobby", entity="Cricket")
    assert _held(memory, "hobby") == ["Chess", "Cricket"]


def test_giving_both_an_entity_and_a_value_is_refused_by_the_sdk(memory: Memory):
    with pytest.raises(ValueError):
        memory.remember_fact("Hareesh", "lives_in", entity="Pune", value="Pune", cardinality="one")


def test_a_start_date_without_a_timezone_is_refused(client: TestClient, api_key: str):
    response = client.post(
        "/v1/facts",
        headers={"Authorization": f"Bearer {api_key}"},
        json={
            "scope": {"user": "hareesh"},
            "fact": {
                "subject": "Hareesh",
                "predicate": "lives_in",
                "cardinality": "one",
                "object": {"entity": "Pune"},
                "valid_from": "2026-01-01T00:00:00",
            },
        },
    )
    assert response.status_code == 422


def test_a_future_start_is_not_current_yet(memory: Memory):
    soon = datetime.now(UTC) + 10 * DAY
    memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one", valid_from=soon)
    assert _held(memory, "lives_in") == []
    assert _held(memory, "lives_in", as_of=soon + DAY) == ["Pune"]


def test_a_statement_is_written_when_none_is_given(memory: Memory):
    written = memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one")
    statement = written.facts[0].statement
    assert "Hareesh" in statement and "Pune" in statement


def test_a_value_at_the_length_limit_is_kept_and_one_past_it_refused(memory: Memory):
    memory.remember_fact("Hareesh", "bio", value="x" * 4000, cardinality="one")
    code = _code(lambda: memory.remember_fact("Hareesh", "bio", value="y" * 4001, cardinality="one"))
    assert code == ("validation_failed", 422)


def test_names_in_other_scripts_are_matched_ignoring_case(memory: Memory):
    memory.remember_fact("Ünal Çelik", "lives_in", entity="İzmir", cardinality="one")
    memory.remember_fact("ünal çelik", "works_at", entity="Acme", cardinality="one")
    assert len({fact.subject.id for fact in memory.facts()}) == 1


def test_an_unknown_subject_id_is_not_found(memory: Memory):
    code = _code(lambda: memory.remember_fact(None, "lives_in", subject_id=uuid4(), entity="Pune", cardinality="one"))
    assert code == ("not_found", 404)


def test_an_unknown_object_entity_id_is_not_found(memory: Memory):
    code = _code(lambda: memory.remember_fact("Hareesh", "lives_in", entity_id=uuid4(), cardinality="one"))
    assert code == ("not_found", 404)


def test_facts_written_in_one_user_scope_are_invisible_to_another(client: TestClient, api_key: str, memory: Memory):
    written = memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one")
    stranger = Memory(api_key=api_key, user="someone-else", http_client=client)
    assert stranger.facts() == []
    assert _code(lambda: stranger.retract(written.facts[0].id)) == ("not_found", 404)


def test_an_earlier_start_for_the_same_value_adds_its_own_period(memory: Memory):
    memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one", valid_from=START)
    earlier = memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one", valid_from=START - 60 * DAY)
    assert _rule(earlier) == "backfill"
    assert _held(memory, "lives_in", as_of=START - 30 * DAY) == ["Pune"]
    assert _held(memory, "lives_in") == ["Pune"]


def test_a_later_start_for_the_same_value_restates_it(memory: Memory):
    memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one", valid_from=START)
    later = memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one", valid_from=START + 60 * DAY)
    assert _rule(later) == "restate"
    assert _held(memory, "lives_in", as_of=START + DAY) == ["Pune"]
    assert _held(memory, "lives_in") == ["Pune"]


def test_listings_for_a_scope_never_written_are_empty(client: TestClient, api_key: str):
    stranger = Memory(api_key=api_key, user="never-written", http_client=client)
    assert stranger.facts() == [] and stranger.entities() == []
