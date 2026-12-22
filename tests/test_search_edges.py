from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

import pytest
from agentmem_server.domain.enums import Cardinality, EraseTargetKind, ScopeKind
from agentmem_server.domain.erasure import EraseRequest
from agentmem_server.domain.inputs import CorrectionInput, ObjectInput, RetractionInput
from agentmem_server.domain.models import FactFilter, ScopeRef, TimeFilter
from agentmem_server.domain.reads import ContextRequest, SearchHit, SearchRequest
from agentmem_server.services.erasure import EraseService
from agentmem_server.services.reads import ReadService
from agentmem_server.services.runtime import Runtime
from agentmem_server.services.writes import WriteService
from agentmem_server.store.log import WriteContext
from agentmem_server.store.scopes import Project, ensure_project

from .helpers import USER, remember


def _note(runtime: Runtime, project: Project, statement: str, *, subject: str = "Hareesh", **extra: object) -> UUID:
    written = remember(
        runtime,
        project,
        "note",
        value=statement,
        subject=subject,
        statement=statement,
        cardinality=Cardinality.MANY,
        **extra,
    )
    return written.facts[0].id


def _search(
    runtime: Runtime, project: Project, query: str, k: int = 10, scope: ScopeRef = USER, **request: object
) -> list[SearchHit]:
    asked = SearchRequest.model_validate({"query": query, "k": k, **request})
    return ReadService(runtime).search(project, scope, asked, WriteContext()).hits


def _ids(hits: list[SearchHit]) -> list[UUID]:
    return [hit.fact.id for hit in hits]


def _texts(hits: list[SearchHit]) -> list[UUID]:
    return [hit.fact.id for hit in hits if "text" in hit.matched_by]


@pytest.mark.parametrize("query", ["?!", "...", "--", "   ", "&&&"])
def test_a_query_without_words_finds_nothing_and_does_not_fail(runtime: Runtime, project: Project, query: str):
    _note(runtime, project, "keeps bees on the roof")
    assert _texts(_search(runtime, project, query)) == []


def test_a_single_letter_query_does_not_fail(runtime: Runtime, project: Project):
    _note(runtime, project, "a plan for the weekend")
    assert isinstance(_search(runtime, project, "a"), list)


def test_k_of_one_returns_only_the_best_hit(runtime: Runtime, project: Project):
    best = _note(runtime, project, "owns a red kayak")
    _note(runtime, project, "owns a blue bicycle")
    assert _ids(_search(runtime, project, "red kayak", k=1)) == [best]


def test_the_same_query_twice_gives_the_same_order(runtime: Runtime, project: Project):
    for index in range(12):
        _note(runtime, project, f"visited the harbour on trip {index}")
    first = _ids(_search(runtime, project, "harbour trip"))
    assert first and first == _ids(_search(runtime, project, "harbour trip"))


def test_numbers_in_statements_are_searchable(runtime: Runtime, project: Project):
    flat = _note(runtime, project, "lives in flat 1701 on the top floor")
    _note(runtime, project, "parks in bay 22")
    assert _texts(_search(runtime, project, "1701"))[:1] == [flat]


def test_case_and_punctuation_in_the_query_do_not_matter(runtime: Runtime, project: Project):
    kite = _note(runtime, project, "flies a kite on Sundays")
    assert _texts(_search(runtime, project, "KITE!!! sundays???"))[:1] == [kite]


def test_a_part_of_a_hyphenated_word_is_found(runtime: Runtime, project: Project):
    hyphen = _note(runtime, project, "mentor is Jean-Luc from the chess club")
    assert hyphen in _texts(_search(runtime, project, "Luc"))


def test_repeated_query_words_count_once(runtime: Runtime, project: Project):
    once = _note(runtime, project, "drinks oolong tea")
    assert _search(runtime, project, "oolong oolong oolong")[0].fact.id == once
    plain = _search(runtime, project, "oolong")[0]
    repeated = _search(runtime, project, "oolong oolong oolong")[0]
    assert repeated.score == pytest.approx(plain.score)


def test_a_very_long_query_is_handled(runtime: Runtime, project: Project):
    target = _note(runtime, project, "collects vintage typewriters")
    words = " ".join(f"filler{index}" for index in range(400))
    hits = _search(runtime, project, f"{words} typewriters")
    assert target in _texts(hits)


def test_a_query_of_only_numbers_finds_the_number(runtime: Runtime, project: Project):
    code = _note(runtime, project, "gate code changed to 4471")
    assert _texts(_search(runtime, project, "4471")) == [code]


def test_a_retracted_fact_is_not_found_by_its_words(runtime: Runtime, project: Project):
    fact = _note(runtime, project, "allergic to walnuts")
    WriteService(runtime).retract(project, USER, fact, RetractionInput(reason="wrong"), WriteContext())
    assert fact not in _ids(_search(runtime, project, "walnuts"))


def test_a_corrected_fact_is_found_by_its_new_words_only(runtime: Runtime, project: Project):
    written = remember(runtime, project, "lives_in", "Pune")
    WriteService(runtime).correct(
        project,
        USER,
        written.facts[0].id,
        CorrectionInput(object=ObjectInput(entity="Mysuru")),
        WriteContext(),
    )
    found = [hit.fact.object.display for hit in _search(runtime, project, "Mysuru")]
    assert found[:1] == ["Mysuru"]
    assert "Pune" not in [hit.fact.object.display for hit in _search(runtime, project, "Pune lives")]


def test_an_ended_value_is_found_when_asking_about_the_past(runtime: Runtime, project: Project):
    remember(runtime, project, "lives_in", "Pune", start=datetime(2024, 1, 1, tzinfo=UTC))
    remember(runtime, project, "lives_in", "Hyderabad", start=datetime(2026, 1, 1, tzinfo=UTC))
    past = _search(runtime, project, "Pune", time=TimeFilter(as_of=datetime(2025, 1, 1, tzinfo=UTC)))
    now = _search(runtime, project, "Pune")
    assert [hit.fact.object.display for hit in past][:1] == ["Pune"]
    assert "Pune" not in [hit.fact.object.display for hit in now]


def test_contested_values_are_found_by_their_words(runtime: Runtime, project: Project):
    remember(runtime, project, "lives_in", "Pune")
    remember(runtime, project, "lives_in", "Delhi", source_kind="agent_message")
    hits = _search(runtime, project, "Delhi")
    assert [hit.fact.object.display for hit in hits][:1] == ["Delhi"]


def test_words_from_another_project_are_never_found(runtime: Runtime, project: Project):
    with runtime.db.transaction(system=True) as conn:
        other = ensure_project(conn, f"{project.name}-other")
    _note(runtime, other, "secret project codename bluefinch")
    assert _search(runtime, project, "bluefinch") == []


def test_words_from_another_user_are_never_found(runtime: Runtime, project: Project):
    _note(runtime, project, "private note about marigolds", scope=ScopeRef(user="someone-else"))
    assert _search(runtime, project, "marigolds") == []


def test_a_published_fact_is_found_by_its_words_from_another_user(runtime: Runtime, project: Project):
    agent = ScopeRef(user="hareesh", agent="planner")
    fact = _note(runtime, project, "team standup moved to 9am", scope=agent)
    WriteService(runtime).publish(project, agent, fact, ScopeKind.PROJECT, WriteContext())
    hits = _search(runtime, project, "standup", scope=ScopeRef(user="someone-else"))
    assert [hit.fact.statement for hit in hits][:1] == ["team standup moved to 9am"]


def test_the_predicate_filter_applies_to_text_matches(runtime: Runtime, project: Project):
    _note(runtime, project, "likes the colour teal")
    remember(runtime, project, "favourite_colour", value="teal")
    hits = _search(runtime, project, "teal", filters=FactFilter(predicates=["favourite_colour"]))
    assert hits and all(hit.fact.predicate == "favourite_colour" for hit in hits)


def test_the_entity_filter_applies_to_text_matches(runtime: Runtime, project: Project):
    _note(runtime, project, "Asha plays the sitar", subject="Asha Rao")
    _note(runtime, project, "Ravi plays the sitar", subject="Ravi Menon")
    asha = _search(runtime, project, "Asha Rao")[0].fact.subject.id
    hits = _search(runtime, project, "sitar", filters=FactFilter(entity_ids=[asha]))
    assert [hit.fact.subject.name for hit in hits] == ["Asha Rao"]


def test_more_matched_rare_words_rank_higher(runtime: Runtime, project: Project):
    for index in range(40):
        _note(runtime, project, f"Person {index} likes tea", subject=f"Person {index}")
    one = _note(runtime, project, "bought a saxophone")
    two = _note(runtime, project, "bought a saxophone and a metronome")
    texts = _texts(_search(runtime, project, "saxophone metronome"))
    assert texts.index(two) < texts.index(one)


def test_the_answer_ranks_first_among_many_people_with_similar_names(runtime: Runtime, project: Project):
    for index in range(60):
        remember(runtime, project, "lives_in", "Leeds", subject=f"Asha Rao {index}")
    remember(runtime, project, "lives_in", "Goa", subject="Asha Rao 4242")
    hits = _search(runtime, project, "where does Asha Rao 4242 live")
    assert (hits[0].fact.subject.name, hits[0].fact.object.display) == ("Asha Rao 4242", "Goa")


def test_changing_a_statement_reindexes_its_words(runtime: Runtime, project: Project):
    fact = _note(runtime, project, "drives an old hatchback")
    with runtime.db.transaction(system=True) as conn:
        conn.execute("UPDATE facts SET statement = 'drives a new roadster' WHERE id = %s", (fact,))
    assert fact in _texts(_search(runtime, project, "roadster"))
    assert fact not in _texts(_search(runtime, project, "hatchback"))


def test_service_connections_run_without_jit(runtime: Runtime):
    with runtime.db.read(system=True) as conn:
        row = conn.execute("SHOW jit").fetchone()
    assert row is not None and row["jit"] == "off"


def test_a_name_with_an_apostrophe_is_found_by_either_part(runtime: Runtime, project: Project):
    fact = _note(runtime, project, "dentist is Dr O'Brien")
    assert fact in _texts(_search(runtime, project, "OBrien Brien"))


def test_every_distinct_word_of_a_long_statement_is_indexed(runtime: Runtime, project: Project):
    words = [f"w{index}" for index in range(300)]
    fact = _note(runtime, project, " ".join(words + words))
    with runtime.db.read(project.id) as conn:
        row = conn.execute("SELECT count(*) AS n FROM fact_terms WHERE fact_id = %s", (fact,)).fetchone()
    assert row == {"n": 300}
    assert fact in _texts(_search(runtime, project, "w299"))


def test_erasing_a_scope_removes_its_indexed_words(runtime: Runtime, project: Project):
    session = ScopeRef(user="hareesh", agent="bot", session="s1")
    fact = _note(runtime, project, "felt dizzy after lunch", scope=session)
    report = EraseService(runtime).erase(project, session, EraseRequest(target=EraseTargetKind.SCOPE), WriteContext())
    assert report.verified
    with runtime.db.read(project.id) as conn:
        row = conn.execute("SELECT count(*) AS n FROM fact_terms WHERE fact_id = %s", (fact,)).fetchone()
    assert row == {"n": 0}


def test_a_filter_that_excludes_everything_returns_nothing(runtime: Runtime, project: Project):
    _note(runtime, project, "practises archery")
    assert _search(runtime, project, "archery", filters=FactFilter(predicates=["no_such_predicate"])) == []


def test_history_search_finds_every_value_a_slot_has_held(runtime: Runtime, project: Project):
    remember(runtime, project, "lives_in", "Pune", start=datetime(2024, 1, 1, tzinfo=UTC))
    remember(runtime, project, "lives_in", "Hyderabad", start=datetime(2026, 1, 1, tzinfo=UTC))
    hits = _search(runtime, project, "Hareesh lives in", time=TimeFilter(include_history=True))
    assert {"Pune", "Hyderabad"} <= {hit.fact.object.display for hit in hits}


def test_asking_for_more_hits_than_exist_returns_every_match(runtime: Runtime, project: Project):
    made = {_note(runtime, project, f"owns a gecko named Gecko{index}") for index in range(3)}
    assert made <= set(_ids(_search(runtime, project, "gecko", k=200)))


def test_search_and_context_agree_on_the_first_fact(runtime: Runtime, project: Project):
    _note(runtime, project, "allergic to shellfish")
    _note(runtime, project, "likes hiking")
    hits = _search(runtime, project, "shellfish allergy")
    context = ReadService(runtime).context(
        project, USER, ContextRequest(query="shellfish allergy", token_budget=500), WriteContext()
    )
    assert context.facts and context.facts[0].id == hits[0].fact.id


def test_a_fact_written_in_one_call_is_searchable_in_the_next(runtime: Runtime, project: Project):
    fact = _note(runtime, project, "renewed passport today")
    assert _texts(_search(runtime, project, "passport")) == [fact]
