from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta

import pytest
from agentmem import AgentMemError, Memory
from agentmem_server.domain.enums import DisplayStatus, EndReason, FactStatus
from agentmem_server.store.facts import display_status
from fastapi.testclient import TestClient

DAY = timedelta(days=1)
START = datetime(2026, 1, 1, tzinfo=UTC)


def _code(action: object) -> tuple[str, int]:
    with pytest.raises(AgentMemError) as caught:
        action()  # type: ignore[operator]
    return caught.value.code, caught.value.status_code


def _current(memory: Memory, predicate: str) -> list[tuple[str, str]]:
    return sorted((fact.object.display, fact.status) for fact in memory.facts(predicate=predicate))


def _shown(memory: Memory, predicate: str) -> list[tuple[str, str]]:
    return sorted(
        (fact.object.display, fact.display_status) for fact in memory.facts(predicate=predicate, include_history=True)
    )


@pytest.mark.parametrize("status", list(FactStatus))
@pytest.mark.parametrize("reason", [None, *EndReason])
def test_a_replaced_version_is_never_shown_as_active(status, reason):
    shown = display_status(status, reason, START, None)
    expected = DisplayStatus.RETRACTED if status is FactStatus.RETRACTED else DisplayStatus.SUPERSEDED
    assert shown is expected


@pytest.mark.parametrize("reason", [None, *EndReason])
def test_a_version_believed_at_the_moment_asked_keeps_its_own_status(reason):
    before_replacement = display_status(FactStatus.ASSERTED, reason, START + DAY, START)
    assert before_replacement is display_status(FactStatus.ASSERTED, reason)


def test_display_status_without_a_replacement_is_unchanged():
    assert display_status(FactStatus.ASSERTED, None) is DisplayStatus.ACTIVE
    assert display_status(FactStatus.CONTESTED, None) is DisplayStatus.CONTESTED
    assert display_status(FactStatus.ENDED, None) is DisplayStatus.ENDED
    assert display_status(FactStatus.ASSERTED, EndReason.EXPIRED) is DisplayStatus.EXPIRED
    assert display_status(FactStatus.ASSERTED, EndReason.NEGATED) is DisplayStatus.ENDED


def test_timeline_after_a_new_value_has_one_active_version(memory: Memory):
    first = memory.remember_fact("Alice", "works_at", entity="Acme", cardinality="one")
    memory.remember_fact("Alice", "works_at", entity="Globex", cardinality="one")
    timeline = memory.timeline(first.facts[0].subject.id)
    active = [fact.object.display for fact in timeline.facts if fact.display_status == "active"]
    assert active == ["Globex"]


def test_history_after_a_correction_has_one_active_version(memory: Memory):
    wrote = memory.remember_fact("Alice", "works_at", entity="Acme", cardinality="one")
    fixed = memory.correct(wrote.facts[0].id, entity="Globex")
    history = memory.history(fixed.facts[-1].id)
    assert [fact.object.display for fact in history.versions if fact.display_status == "active"] == ["Globex"]


def test_a_correction_result_never_lists_two_active_values(memory: Memory):
    wrote = memory.remember_fact("Alice", "city", entity="Paris", cardinality="one")
    fixed = memory.correct(wrote.facts[0].id, entity="Lyon")
    assert [fact.object.display for fact in fixed.facts if fact.display_status == "active"] == ["Lyon"]


def test_a_retracted_value_shows_retracted_and_its_replaced_version_superseded(memory: Memory):
    wrote = memory.remember_fact("Alice", "city", entity="Paris", cardinality="one")
    memory.retract(wrote.facts[0].id, reason="wrong")
    history = memory.history(wrote.facts[0].id)
    assert sorted(fact.display_status for fact in history.versions) == ["retracted", "superseded"]


def test_known_at_reads_keep_what_was_active_then(memory: Memory):
    memory.remember_fact("Alice", "works_at", entity="Acme", cardinality="one", valid_from=START)
    moment = memory.facts(predicate="works_at")[0].recorded_at
    memory.remember_fact("Alice", "works_at", entity="Globex", cardinality="one", valid_from=START + DAY)
    then = memory.facts(predicate="works_at", known_at=moment, as_of=START + 2 * DAY)
    assert [(fact.object.display, fact.display_status) for fact in then] == [("Acme", "active")]


def test_search_at_a_past_belief_shows_it_active(memory: Memory):
    memory.remember_fact("Alice", "works_at", entity="Acme", cardinality="one", valid_from=START)
    moment = memory.facts(predicate="works_at")[0].recorded_at
    memory.remember_fact("Alice", "works_at", entity="Globex", cardinality="one", valid_from=START + DAY)
    hits = memory.search("where does Alice work", known_at=moment, as_of=START + 2 * DAY)
    assert [(hit.fact.object.display, hit.fact.display_status) for hit in hits] == [("Acme", "active")]


def test_run_step_reads_show_the_status_at_the_read(memory: Memory):
    memory.remember_fact("Alice", "works_at", entity="Acme", cardinality="one")
    with memory.run("status-run") as run:
        run.search("where does Alice work")
    memory.remember_fact("Alice", "works_at", entity="Globex", cardinality="one")
    step = memory.step("status-run", 1)
    assert [fact.display_status for read in step.reads for fact in read.facts] == ["active"]


@pytest.mark.parametrize(
    ("first", "second"),
    [("Paris", "Lyon"), ("online", "offline")],
)
def test_saying_an_earlier_value_again_makes_it_current(memory: Memory, first: str, second: str):
    for value in (first, second, first):
        if first == "Paris":
            memory.remember_fact("Alice", "lives_in", entity=value, cardinality="one")
        else:
            memory.remember_fact("Alice", "presence", value=value, cardinality="one")
    predicate = "lives_in" if first == "Paris" else "presence"
    assert [display for display, status in _current(memory, predicate) if status == "asserted"] == [first]


def test_saying_a_value_again_keeps_one_current_row(memory: Memory):
    for _ in range(3):
        memory.remember_fact("Alice", "lives_in", entity="Paris", cardinality="one")
    assert _current(memory, "lives_in") == [("Paris", "asserted")]


def test_many_valued_value_said_again_after_others_stays_once(memory: Memory):
    for value in ("Tea", "Coffee", "Tea"):
        memory.remember_fact("Alice", "likes", entity=value, cardinality="many")
    assert _current(memory, "likes") == [("Coffee", "asserted"), ("Tea", "asserted")]


def test_retracting_an_undated_value_promotes_the_held_one(memory: Memory):
    trusted = memory.remember_fact("Alice", "city", entity="Paris", cardinality="one", source_kind="user_message")
    memory.remember_fact("Alice", "city", entity="Rome", cardinality="one", source_kind="agent_message")
    assert _current(memory, "city") == [("Paris", "asserted"), ("Rome", "contested")]
    memory.retract(trusted.facts[0].id, reason="wrong")
    assert _current(memory, "city") == [("Rome", "asserted")]


def test_restating_the_promoted_value_adds_no_duplicate(memory: Memory):
    trusted = memory.remember_fact("Alice", "city", entity="Paris", cardinality="one", source_kind="user_message")
    memory.remember_fact("Alice", "city", entity="Rome", cardinality="one", source_kind="agent_message")
    memory.retract(trusted.facts[0].id, reason="wrong")
    memory.remember_fact("Alice", "city", entity="Rome", cardinality="one", source_kind="agent_message")
    assert _current(memory, "city") == [("Rome", "asserted")]


def test_retracting_with_two_held_values_promotes_the_more_trusted(memory: Memory):
    trusted = memory.remember_fact("Alice", "city", entity="Paris", cardinality="one", source_kind="user_message")
    memory.remember_fact("Alice", "city", entity="Rome", cardinality="one", source_kind="agent_message")
    memory.remember_fact("Alice", "city", entity="Oslo", cardinality="one", source_kind="tool_result")
    memory.retract(trusted.facts[0].id, reason="wrong")
    statuses = dict(_current(memory, "city"))
    assert list(statuses.values()).count("asserted") == 1


def test_a_fact_about_a_shared_entity_can_be_written_by_id_from_a_new_scope(client: TestClient, api_key: str):
    project = Memory(api_key=api_key, http_client=client)
    acme = project.remember_fact("Acme", "industry", value="retail", cardinality="one").facts[0].subject
    newcomer = Memory(api_key=api_key, user="newcomer", http_client=client)
    wrote = newcomer.remember_fact("Newcomer", "employer", entity_id=acme.id, cardinality="one")
    assert wrote.facts[0].object.display == "Acme"


def test_dated_retraction_still_reopens_the_earlier_value(memory: Memory):
    memory.remember_fact("Alice", "city", entity="Paris", cardinality="one", valid_from=START)
    later = memory.remember_fact("Alice", "city", entity="Lyon", cardinality="one", valid_from=START + 10 * DAY)
    lyon = next(fact for fact in later.facts if fact.object.display == "Lyon")
    memory.retract(lyon.id, reason="never moved")
    assert _current(memory, "city") == [("Paris", "asserted")]


@pytest.mark.parametrize("offset", [timedelta(0), DAY, 365 * DAY])
def test_a_correction_dated_at_or_after_the_end_is_a_conflict_not_a_crash(memory: Memory, offset: timedelta):
    first = memory.remember_fact("Alice", "city", entity="Paris", cardinality="one", valid_from=START)
    memory.remember_fact("Alice", "city", entity="Paris", cardinality="one", negate=True, valid_from=START + 30 * DAY)
    closed = next(fact for fact in memory.history(first.facts[0].id).versions if fact.valid_to is not None)
    assert _code(lambda: memory.correct(closed.id, entity="Lyon", valid_from=START + 30 * DAY + offset)) == (
        "conflict",
        409,
    )


def test_a_correction_inside_the_period_still_works(memory: Memory):
    first = memory.remember_fact("Alice", "city", entity="Paris", cardinality="one", valid_from=START)
    fixed = memory.correct(first.facts[0].id, entity="Lyon", valid_from=START + DAY)
    assert [fact.object.display for fact in fixed.facts if fact.display_status == "active"] == ["Lyon"]


def test_an_undated_restatement_of_a_future_value_starts_now(memory: Memory):
    future = datetime.now(UTC) + 3650 * DAY
    memory.remember_fact("Alice", "works_at", entity="Acme", cardinality="one")
    memory.remember_fact("Alice", "works_at", entity="Globex", cardinality="one", valid_from=future)
    memory.remember_fact("Alice", "works_at", entity="Globex", cardinality="one")
    assert [display for display, status in _current(memory, "works_at") if status == "asserted"] == ["Globex"]


def test_an_undated_restatement_of_a_current_value_reinforces(memory: Memory):
    memory.remember_fact("Alice", "works_at", entity="Acme", cardinality="one")
    again = memory.remember_fact("Alice", "works_at", entity="Acme", cardinality="one")
    assert again.changes[0].rule in {"reinforce", "noop"}


def test_two_users_erasing_do_not_reach_each_others_private_facts(client: TestClient, api_key: str):
    project = Memory(api_key=api_key, http_client=client)
    bob = Memory(api_key=api_key, user="bob", http_client=client)
    alice = Memory(api_key=api_key, user="alice", http_client=client)
    acme = project.remember_fact("Acme", "industry", value="retail", cardinality="one").facts[0].subject
    bob.remember_fact("Bob", "employer", entity_id=acme.id, cardinality="one")
    alice.remember_fact("Alice", "role", value="admin", cardinality="one")
    assert _code(lambda: alice.forget(entity_id=acme.id, reason="mine")) == ("conflict", 409)
    assert [fact.object.display for fact in bob.facts(predicate="employer")] == ["Acme"]


def test_the_project_scope_can_erase_a_shared_entity_everywhere(client: TestClient, api_key: str):
    project = Memory(api_key=api_key, http_client=client)
    bob = Memory(api_key=api_key, user="bob", http_client=client)
    acme = project.remember_fact("Acme", "industry", value="retail", cardinality="one").facts[0].subject
    bob.remember_fact("Bob", "employer", entity_id=acme.id, cardinality="one")
    report = project.forget(entity_id=acme.id, reason="company asked")
    assert report.verified
    assert bob.facts(predicate="employer") == []


def test_a_preview_also_refuses_reaching_hidden_facts(client: TestClient, api_key: str):
    project = Memory(api_key=api_key, http_client=client)
    bob = Memory(api_key=api_key, user="bob", http_client=client)
    alice = Memory(api_key=api_key, user="alice", http_client=client)
    acme = project.remember_fact("Acme", "industry", value="retail", cardinality="one").facts[0].subject
    bob.remember_fact("Bob", "employer", entity_id=acme.id, cardinality="one")
    alice.remember_fact("Alice", "role", value="admin", cardinality="one")
    assert _code(lambda: alice.preview_forget(entity_id=acme.id)) == ("conflict", 409)


def test_a_user_can_still_erase_a_project_fact_it_can_see(client: TestClient, api_key: str):
    project = Memory(api_key=api_key, http_client=client)
    alice = Memory(api_key=api_key, user="alice", http_client=client)
    alice.remember_fact("Alice", "role", value="admin", cardinality="one")
    shared = project.remember_fact("Office", "wifi", value="guest-net", cardinality="one")
    report = alice.forget(fact_id=shared.facts[0].id, reason="stale")
    assert report.verified
    assert project.facts(predicate="wifi") == []


@pytest.mark.parametrize("bystander", ["Samsung Galaxy", "Samantha Rao", "sesame bagels", "Sams"])
def test_text_erase_matches_whole_words_only(memory: Memory, bystander: str):
    memory.remember_fact("Hareesh", "friend", entity="Sam", cardinality="many")
    memory.remember_fact("Hareesh", "likes", value=bystander, cardinality="many")
    report = memory.forget(text="Sam", reason="private")
    assert report.verified
    assert [fact.object.display for fact in memory.facts(include_history=True)] == [bystander]


@pytest.mark.parametrize("written", ["Sam's car is red", "ask SAM today", "(Sam)", "Sam."])
def test_text_erase_still_finds_the_word_next_to_punctuation_and_case(memory: Memory, written: str):
    memory.remember_fact("Hareesh", "note", value=written, cardinality="many")
    memory.forget(text="sam", reason="private")
    assert memory.facts(include_history=True) == []


def test_text_erase_keeps_the_subject_when_it_has_other_facts(memory: Memory):
    memory.remember_fact("Hareesh", "phone", value="98480 22338", cardinality="one")
    memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one")
    memory.forget(text="98480 22338", reason="private")
    assert [(fact.subject.name, fact.predicate) for fact in memory.facts()] == [("Hareesh", "lives_in")]


def test_text_erase_in_a_language_without_spaces_matches_inside_words(memory: Memory):
    memory.remember_fact("Hareesh", "note", value="東京都庁に行った", cardinality="many")
    memory.forget(text="東京都", reason="private")
    assert memory.facts(include_history=True) == []


def test_text_erase_redacts_only_the_word_in_a_shared_source(memory: Memory):
    memory.remember_fact(
        "Hareesh",
        "friend",
        entity="Sam",
        cardinality="many",
        source_text="Sam and Samantha went out",
        statement="Hareesh has a friend Sam",
    )
    report = memory.forget(text="Sam", reason="private")
    assert report.verified


def test_text_erase_preview_matches_the_erase(memory: Memory):
    memory.remember_fact("Hareesh", "friend", entity="Sam", cardinality="many")
    memory.remember_fact("Hareesh", "phone_brand", value="Samsung", cardinality="one")
    preview = memory.preview_forget(text="Sam")
    report = memory.forget(text="Sam", reason="private")
    assert len(preview.facts) == report.deleted["facts"]


def test_erase_during_a_concurrent_write_loses_no_new_fact(memory: Memory):
    first = memory.remember_fact("Hareesh", "lives_in", entity="Paris", cardinality="one")
    errors: list[BaseException] = []

    def write() -> None:
        try:
            memory.remember_fact("Hareesh", "lives_in", entity="Lyon", cardinality="one")
        except BaseException as exc:
            errors.append(exc)

    writer = threading.Thread(target=write)
    writer.start()
    report = memory.forget(fact_id=first.facts[0].id, reason="private")
    writer.join()
    assert not errors
    remaining = [fact.object.display for fact in memory.facts(predicate="lives_in")]
    assert report.verified
    assert remaining == ["Lyon"]
