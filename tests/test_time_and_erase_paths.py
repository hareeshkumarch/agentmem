from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from uuid import uuid4

import pytest
from agentmem import AgentMemError, Memory
from fastapi.testclient import TestClient

DAY = timedelta(days=1)
START = datetime(2026, 1, 1, tzinfo=UTC)
IST = timezone(timedelta(hours=5, minutes=30))


def _held(memory: Memory, predicate: str, **time: object) -> list[str]:
    return sorted(fact.object.display for fact in memory.facts(predicate=predicate, **time))  # type: ignore[arg-type]


def _moves(memory: Memory) -> None:
    memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one", valid_from=START)
    memory.remember_fact("Hareesh", "lives_in", entity="Hyderabad", cardinality="one", valid_from=START + 10 * DAY)


def _code(action: object) -> tuple[str, int]:
    with pytest.raises(AgentMemError) as caught:
        action()  # type: ignore[operator]
    return caught.value.code, caught.value.status_code


def test_before_anything_started_memory_holds_nothing(memory: Memory):
    _moves(memory)
    assert _held(memory, "lives_in", as_of=START - DAY) == []


def test_a_period_includes_its_start_and_excludes_its_end(memory: Memory):
    _moves(memory)
    assert _held(memory, "lives_in", as_of=START) == ["Pune"]
    assert _held(memory, "lives_in", as_of=START + 10 * DAY) == ["Hyderabad"]
    assert _held(memory, "lives_in", as_of=START + 10 * DAY - timedelta(microseconds=1)) == ["Pune"]


def test_the_same_instant_in_another_timezone_gives_the_same_answer(memory: Memory):
    _moves(memory)
    instant = START + 10 * DAY - timedelta(minutes=1)
    assert _held(memory, "lives_in", as_of=instant) == _held(memory, "lives_in", as_of=instant.astimezone(IST))


def test_far_future_as_of_shows_current_values(memory: Memory):
    _moves(memory)
    assert _held(memory, "lives_in", as_of=START + 3650 * DAY) == ["Hyderabad"]


def test_include_history_shows_every_period(memory: Memory):
    _moves(memory)
    assert _held(memory, "lives_in", include_history=True) == ["Hyderabad", "Pune"]


def test_known_at_shows_what_memory_believed_then(memory: Memory):
    memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one", valid_from=START)
    believed = datetime.now(UTC)
    memory.remember_fact("Hareesh", "lives_in", entity="Hyderabad", cardinality="one", valid_from=START + DAY)
    assert _held(memory, "lives_in", known_at=believed) == ["Pune"]
    assert _held(memory, "lives_in") == ["Hyderabad"]


def test_known_at_before_the_first_write_is_empty(memory: Memory):
    before = datetime.now(UTC)
    memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one")
    assert _held(memory, "lives_in", known_at=before) == []


def test_known_at_before_a_correction_still_shows_the_wrong_value(memory: Memory):
    written = memory.remember_fact("Hareesh", "lives_in", entity="Pnue", cardinality="one", valid_from=START)
    believed = datetime.now(UTC)
    memory.correct(written.facts[0].id, entity="Pune")
    assert _held(memory, "lives_in", known_at=believed, as_of=START + DAY) == ["Pnue"]
    assert _held(memory, "lives_in", as_of=START + DAY) == ["Pune"]


def test_a_closed_many_valued_fact_leaves_the_others(memory: Memory):
    memory.remember_fact("Hareesh", "speaks", entity="Telugu", cardinality="many", valid_from=START)
    memory.remember_fact("Hareesh", "speaks", entity="French", cardinality="many", valid_from=START)
    memory.remember_fact("Hareesh", "speaks", entity="French", cardinality="many", valid_from=START + DAY, negate=True)
    assert _held(memory, "speaks") == ["Telugu"]
    assert _held(memory, "speaks", as_of=START + DAY / 2) == ["French", "Telugu"]


def test_the_sdk_refuses_times_without_a_timezone(memory: Memory):
    with pytest.raises(ValueError):
        memory.facts(as_of=datetime(2026, 1, 1))


def test_the_api_refuses_query_times_without_a_timezone(client: TestClient, api_key: str, memory: Memory):
    memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one")
    response = client.get(
        "/v1/facts",
        headers={"Authorization": f"Bearer {api_key}"},
        params={"user": "hareesh", "agent": "support-bot", "as_of": "2026-01-01T00:00:00"},
    )
    assert response.status_code == 422


def test_an_unparseable_query_time_is_refused(client: TestClient, api_key: str):
    response = client.get("/v1/facts", headers={"Authorization": f"Bearer {api_key}"}, params={"as_of": "last tuesday"})
    assert response.status_code == 422


def test_preview_lists_what_would_go_and_deletes_nothing(memory: Memory):
    written = memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one")
    preview = memory.preview_forget(fact_id=written.facts[0].id)
    assert [item.id for item in preview.facts] == [written.facts[0].id]
    assert _held(memory, "lives_in") == ["Pune"]


def test_forgetting_a_fact_removes_it_and_its_history(memory: Memory):
    written = memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one")
    report = memory.forget(fact_id=written.facts[0].id, reason="user asked")
    assert report.verified and report.deleted.get("facts", 0) >= 1
    assert _held(memory, "lives_in", include_history=True) == []
    assert _code(lambda: memory.history(written.facts[0].id)) == ("not_found", 404)


def test_forgetting_an_entity_removes_facts_about_it_and_naming_it(memory: Memory):
    memory.remember_fact("Priya", "lives_in", entity="Chennai", cardinality="one")
    memory.remember_fact("Hareesh", "sister", entity="Priya", cardinality="many")
    memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one")
    report = memory.forget(entity="Priya", reason="user asked")
    assert report.verified
    remaining = [(fact.subject.name, fact.object.display) for fact in memory.facts(include_history=True)]
    assert remaining == [("Hareesh", "Pune")]
    assert [entity.name for entity in memory.entities("Priya")] == []


def test_erased_facts_are_not_learned_again(memory: Memory):
    memory.remember_fact("Hareesh", "phone", value="98480 22338", cardinality="one")
    memory.forget(text="98480 22338", reason="private")
    refused = _code(lambda: memory.remember_fact("Hareesh", "phone", value="98480 22338", cardinality="one"))
    assert refused == ("erased_content", 409)
    assert _held(memory, "phone") == []


def test_erased_content_can_be_written_again_when_allowed_explicitly(memory: Memory):
    memory.remember_fact("Hareesh", "phone", value="98480 22338", cardinality="one")
    memory.forget(text="98480 22338", reason="private")
    memory.remember_fact("Hareesh", "phone", value="98480 22338", cardinality="one", allow_erased=True)
    assert _held(memory, "phone") == ["98480 22338"]


def test_forgetting_text_reaches_every_fact_that_mentions_it(memory: Memory):
    memory.remember_fact("Hareesh", "email", value="h@example.org", cardinality="one")
    memory.remember_fact(
        "Hareesh", "note", value="send invoices to h@example.org", cardinality="many", statement="Invoices go by mail."
    )
    memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one")
    memory.forget(text="h@example.org", reason="private")
    assert [fact.predicate for fact in memory.facts(include_history=True)] == ["lives_in"]


def test_forgetting_everything_in_a_scope_leaves_other_users_alone(client: TestClient, api_key: str, memory: Memory):
    other = Memory(api_key=api_key, user="ravi", http_client=client)
    other.remember_fact("Ravi", "lives_in", entity="Delhi", cardinality="one")
    memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one")
    report = memory.forget(everything=True, reason="account closed")
    assert report.verified
    assert memory.facts(include_history=True) == []
    assert [fact.object.display for fact in other.facts()] == ["Delhi"]


def test_an_erasure_report_can_be_read_back(client: TestClient, api_key: str, memory: Memory):
    written = memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one")
    report = memory.forget(fact_id=written.facts[0].id, reason="user asked")
    stored = client.get(f"/v1/erasures/{report.erasure_id}", headers={"Authorization": f"Bearer {api_key}"})
    assert stored.status_code == 200 and stored.json()["erasure_id"] == str(report.erasure_id)


def test_forgetting_an_unknown_fact_is_not_found(memory: Memory):
    memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one")
    assert _code(lambda: memory.forget(fact_id=uuid4()))[1] == 404


def test_forget_needs_exactly_one_target(memory: Memory):
    with pytest.raises(ValueError):
        memory.forget()
    with pytest.raises(ValueError):
        memory.forget(text="a", everything=True)


def test_a_forgotten_fact_leaves_a_tombstone_on_the_entity_timeline(memory: Memory):
    memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one")
    written = memory.remember_fact("Hareesh", "phone", value="12345", cardinality="one")
    memory.forget(fact_id=written.facts[0].id, reason="private")
    hareesh = next(entity.id for entity in memory.entities("Hareesh") if entity.name == "Hareesh")
    timeline = memory.timeline(hareesh)
    assert [tombstone.predicate for tombstone in timeline.tombstones] == ["phone"]
    assert [fact.predicate for fact in timeline.facts] == ["lives_in"]


def test_forgotten_facts_never_reach_context(memory: Memory):
    memory.remember_fact("Hareesh", "phone", value="98480 22338", cardinality="one")
    memory.forget(text="98480 22338", reason="private")
    context = memory.context("What is Hareesh's phone number?", token_budget=500)
    assert "98480" not in context.text and context.facts == []


def test_context_of_empty_memory_is_empty(memory: Memory):
    context = memory.context("Where does Hareesh live?", token_budget=500)
    assert context.facts == [] and context.tokens <= 500


def test_context_stays_inside_its_token_budget(memory: Memory):
    for index in range(30):
        memory.remember_fact("Hareesh", "visited", entity=f"City number {index}", cardinality="many")
    context = memory.context("Which cities did Hareesh visit?", token_budget=60)
    assert context.tokens <= 60
    assert context.omitted > 0


def test_context_as_of_tells_the_past(memory: Memory):
    _moves(memory)
    context = memory.context("Where does Hareesh live?", token_budget=400, as_of=START + DAY)
    assert "Pune" in context.text and "Hyderabad" not in context.text


def test_a_zero_or_huge_token_budget_is_refused(memory: Memory):
    for budget in (0, 200_001):
        assert _code(lambda budget=budget: memory.context("anything", token_budget=budget)) == (
            "validation_failed",
            422,
        )


def test_an_empty_context_question_is_refused(memory: Memory):
    assert _code(lambda: memory.context("", token_budget=100)) == ("validation_failed", 422)


def test_context_reads_are_recorded_on_the_run_step(memory: Memory):
    with memory.run("ctx-run") as run:
        run.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one")
        run.context("Where does Hareesh live?", token_budget=300)
    step = memory.step("ctx-run", 2)
    assert step.reads and [fact.object.display for fact in step.reads[0].facts] == ["Pune"]
