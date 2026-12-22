from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from agentmem import AgentMemError, Memory
from agentmem_server.domain.enums import Cardinality, ValueType
from agentmem_server.domain.models import EntityRef, FactObjectView, FactView
from agentmem_server.retrieval.lexical import text_ranked
from agentmem_server.retrieval.packing import pack, render
from agentmem_server.retrieval.search import query_terms
from agentmem_server.store import facts as fact_store
from agentmem_server.store.entities import entities_named_in
from agentmem_server.store.scopes import ensure_project
from fastapi.testclient import TestClient

from .helpers import USER, remember

START = datetime(2026, 1, 1, tzinfo=UTC)


def _code(action: object) -> tuple[str, int]:
    with pytest.raises(AgentMemError) as caught:
        action()  # type: ignore[operator]
    return caught.value.code, caught.value.status_code


def _found(memory: Memory, query: str, **options: object) -> list[str]:
    return [hit.fact.object.display for hit in memory.search(query, **options)]  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("App runs release v3.14", ["app", "release", "runs", "v3.14"]),
        ("write to bob@example.com", ["bob@example.com", "to", "write"]),
        ("ΟΔΟΣ", ["οδοσ"]),
        ("हिन्दी", ["हिन्दी"]),
        ("".join(chr(ord(char) + 0xFEE0) for char in "CAFE"), ["cafe"]),
        ("", []),
        ("   ", []),
        ("%_\\", []),
    ],
)
def test_query_words_are_split_like_stored_statements(runtime, project, text, expected):
    with runtime.db.read(project.id) as conn:
        assert sorted(query_terms(conn, text)) == expected


@pytest.mark.parametrize(
    ("value", "query"),
    [
        ("release v3.14", "v3.14"),
        ("bob@example.com", "bob@example.com"),
        ("हिन्दी बोलता है", "हिन्दी"),
        ("ΟΔΟΣ ΑΘΗΝΑΣ", "ΟΔΟΣ"),
        ("https://example.org/docs", "example.org"),
        ("3.5 litres", "3.5"),
    ],
)
def test_search_finds_dotted_words_and_other_scripts_by_words(memory: Memory, value: str, query: str):
    for index in range(5):
        memory.remember_fact(f"Person{index}", "note", value=f"filler {index} 14 3", cardinality="many")
    memory.remember_fact("Hareesh", "note", value=value, cardinality="many")
    hits = memory.search(query)
    assert hits and hits[0].fact.object.display == value
    assert "text" in hits[0].matched_by


def test_one_fact_holding_two_common_words_is_found_beyond_the_per_word_limit(runtime, project):
    for index in range(30):
        remember(
            runtime, project, "note", value=f"alphaword item {index}", subject=f"A{index}", cardinality=Cardinality.MANY
        )
        remember(
            runtime, project, "note", value=f"bravoword item {index}", subject=f"B{index}", cardinality=Cardinality.MANY
        )
    both = remember(
        runtime, project, "note", value="alphaword bravoword together", subject="Both", cardinality=Cardinality.MANY
    )
    with runtime.db.read(project.id) as conn:
        visible = [row["id"] for row in conn.execute("SELECT id FROM scopes").fetchall()]
        clause = fact_store.fact_clause(fact_store.TimeFilter())
        found = text_ranked(
            conn,
            visible,
            clause,
            ["alphaword", "bravoword"],
            sample=1000,
            common_share=0.9,
            min_sample=1000,
            per_term=5,
            limit=5,
        )
    assert found.ids[0] == both.facts[0].id


def test_the_same_word_query_gives_the_same_order_every_time(memory: Memory):
    for index in range(25):
        memory.remember_fact(f"Owner{index}", "note", value=f"shared phrase here {index}", cardinality="many")
    first = [hit.fact.id for hit in memory.search("shared phrase", k=10)]
    for _ in range(5):
        assert [hit.fact.id for hit in memory.search("shared phrase", k=10)] == first


@pytest.mark.parametrize("alias", ["Al", "Bo", "Ed"])
def test_a_short_name_is_not_found_inside_longer_words(runtime, project, alias):
    remember(runtime, project, "likes", value="jazz", subject=alias, cardinality=Cardinality.MANY)
    with runtime.db.read(project.id) as conn:
        visible = [row["id"] for row in conn.execute("SELECT id FROM scopes").fetchall()]
        assert entities_named_in(conn, visible, "what is always boxed or edited", 0.6, numbers_must_match=True) == []


@pytest.mark.parametrize("asked", ["ask al about it", "where is AL", "al"])
def test_a_short_name_is_still_found_as_a_whole_word(runtime, project, asked):
    wrote = remember(runtime, project, "likes", value="jazz", subject="Al", cardinality=Cardinality.MANY)
    with runtime.db.read(project.id) as conn:
        visible = [row["id"] for row in conn.execute("SELECT id FROM scopes").fetchall()]
        assert entities_named_in(conn, visible, asked, 0.6, numbers_must_match=True) == [wrote.facts[0].subject.id]


def test_a_misspelt_long_name_is_still_found(runtime, project):
    wrote = remember(runtime, project, "lives_in", "Pune", subject="Lena Novak")
    with runtime.db.read(project.id) as conn:
        visible = [row["id"] for row in conn.execute("SELECT id FROM scopes").fetchall()]
        assert entities_named_in(conn, visible, "where does lenna novak live", 0.6, numbers_must_match=True) == [
            wrote.facts[0].subject.id
        ]


def test_a_short_name_does_not_outrank_the_answer(memory: Memory):
    memory.remember_fact("Al", "likes", value="jazz", cardinality="many")
    memory.remember_fact("Cafe", "menu_staple", value="always on the menu: dosa", cardinality="one")
    hits = memory.search("what is always on the menu")
    assert hits[0].fact.subject.name == "Cafe"


def test_filtering_by_an_entity_id_from_before_a_merge_follows_the_merge(memory: Memory):
    first = memory.remember_fact("Priya", "lives_in", entity="Chennai", cardinality="one").facts[0].subject
    second = memory.remember_fact("Ms Ramesh", "works_at", entity="Acme", cardinality="one").facts[0].subject
    memory.merge_entities(first.id, into=second.id)
    found = sorted(hit.fact.predicate for hit in memory.search("where does she live and work", entity_ids=[first.id]))
    assert found == ["lives_in", "works_at"]


def test_listing_facts_by_an_entity_id_from_before_a_merge_follows_the_merge(memory: Memory):
    first = memory.remember_fact("Priya", "lives_in", entity="Chennai", cardinality="one").facts[0].subject
    second = memory.remember_fact("Ms Ramesh", "works_at", entity="Acme", cardinality="one").facts[0].subject
    memory.merge_entities(first.id, into=second.id)
    assert sorted(fact.predicate for fact in memory.facts(entity_id=first.id)) == ["lives_in", "works_at"]


def test_filtering_by_an_unknown_entity_id_finds_nothing(memory: Memory):
    memory.remember_fact("Priya", "lives_in", entity="Chennai", cardinality="one")
    assert memory.search("Priya", entity_ids=[uuid.uuid4()]) == []


def test_merging_a_shared_entity_into_a_private_one_is_refused(client: TestClient, api_key: str):
    project = Memory(api_key=api_key, http_client=client)
    alice = Memory(api_key=api_key, user="alice", http_client=client)
    bob = Memory(api_key=api_key, user="bob", http_client=client)
    acme = project.remember_fact("Acme", "industry", value="retail", cardinality="one").facts[0].subject
    bob.remember_fact("Bob", "employer", entity_id=acme.id, cardinality="one")
    secret = alice.remember_fact("Acme Codename Zeta", "status", value="secret", cardinality="one").facts[0].subject
    assert _code(lambda: alice.merge_entities(acme.id, into=secret.id)) == ("conflict", 409)
    assert [fact.object.display for fact in bob.facts(predicate="employer")] == ["Acme"]


def test_merging_a_private_entity_into_a_shared_one_works(client: TestClient, api_key: str):
    project = Memory(api_key=api_key, http_client=client)
    alice = Memory(api_key=api_key, user="alice", http_client=client)
    acme = project.remember_fact("Acme", "industry", value="retail", cardinality="one").facts[0].subject
    mine = alice.remember_fact("ACME Corp", "contact", value="sales desk", cardinality="one").facts[0].subject
    alice.merge_entities(mine.id, into=acme.id)
    assert sorted(fact.predicate for fact in alice.facts(entity_id=acme.id)) == ["contact", "industry"]


def test_renaming_a_shared_entity_from_a_user_scope_is_refused(client: TestClient, api_key: str):
    project = Memory(api_key=api_key, http_client=client)
    alice = Memory(api_key=api_key, user="alice", http_client=client)
    acme = project.remember_fact("Acme", "industry", value="retail", cardinality="one").facts[0].subject
    alice.remember_fact("Alice", "role", value="admin", cardinality="one")
    assert _code(lambda: alice.edit_entity(acme.id, name="Acme Private")) == ("conflict", 409)
    assert [entity.name for entity in project.entities("Acme")] == ["Acme"]


def test_adding_an_alias_to_a_shared_entity_from_a_user_scope_is_refused(client: TestClient, api_key: str):
    project = Memory(api_key=api_key, http_client=client)
    alice = Memory(api_key=api_key, user="alice", http_client=client)
    bob = Memory(api_key=api_key, user="bob", http_client=client)
    acme = project.remember_fact("Acme", "industry", value="retail", cardinality="one").facts[0].subject
    alice.remember_fact("Alice", "role", value="admin", cardinality="one")
    bob.remember_fact("Bob", "role", value="sales", cardinality="one")
    assert _code(lambda: alice.add_alias(acme.id, "Project Zeta")) == ("conflict", 409)
    assert bob.entities("Zeta") == []


def test_the_project_scope_can_still_rename_a_shared_entity(client: TestClient, api_key: str):
    project = Memory(api_key=api_key, http_client=client)
    acme = project.remember_fact("Acme", "industry", value="retail", cardinality="one").facts[0].subject
    changed = project.edit_entity(acme.id, name="Acme Ltd")
    assert changed.entity.name == "Acme Ltd"
    assert "Acme" in changed.entity.aliases


def test_a_user_can_rename_its_own_entity(memory: Memory):
    mine = memory.remember_fact("Pet", "species", value="cat", cardinality="one").facts[0].subject
    assert memory.edit_entity(mine.id, name="Milo").entity.name == "Milo"


def _view(subject: str, statement: str) -> FactView:
    subject_ref = EntityRef(id=uuid.uuid5(uuid.NAMESPACE_DNS, subject), name=subject, type=None)
    return FactView.model_construct(
        id=uuid.uuid4(),
        subject=subject_ref,
        statement=statement,
        object=FactObjectView(value_type=ValueType.STRING, value="x", display="x"),
        cardinality=Cardinality.ONE,
    )


class CountingCounter:
    def __init__(self) -> None:
        self.characters = 0

    def count(self, text: str) -> int:
        self.characters += len(text)
        return len(text.encode())


def _lines(facts: list[FactView]) -> dict[uuid.UUID, str]:
    return {fact.id: f"- {fact.statement}" for fact in facts}


def test_packing_counts_text_roughly_once():
    facts = [_view(f"Subject {index % 20}", "word " * 20 + str(index)) for index in range(200)]
    counter = CountingCounter()
    packed = pack(facts, _lines(facts), header="Memory:", budget=100_000, counter=counter)
    assert packed.omitted == 0
    assert counter.characters < 3 * len(packed.text)


@pytest.mark.parametrize("budget", [1, 7, 8, 30, 64, 100, 500, 5000])
def test_packing_never_goes_over_its_budget(budget: int):
    facts = [_view(f"S{index % 3}", "fact number " + "x" * (index * 7 % 50)) for index in range(40)]
    counter = CountingCounter()
    packed = pack(facts, _lines(facts), header="Memory:", budget=budget, counter=counter)
    assert packed.tokens <= budget
    assert packed.tokens == (len(packed.text.encode()) if packed.text else 0)
    assert packed.omitted == len(facts) - len(packed.fact_ids)


def test_packing_skips_a_line_too_long_and_keeps_later_short_ones():
    facts = [_view("A", "y" * 500), _view("A", "short"), _view("B", "also short")]
    packed = pack(facts, _lines(facts), header="Memory:", budget=60, counter=CountingCounter())
    assert packed.fact_ids == [facts[1].id, facts[2].id]


def test_packing_matches_a_full_rerender_choice():
    facts = [_view(f"S{index % 4}", "z" * (index % 9 + 1)) for index in range(30)]
    lines = _lines(facts)
    budget = 120
    chosen: list[FactView] = []
    for fact in facts:
        if len(render("Memory:", [*chosen, fact], lines).encode()) <= budget:
            chosen.append(fact)
    packed = pack(facts, lines, header="Memory:", budget=budget, counter=CountingCounter())
    assert packed.fact_ids == [fact.id for fact in chosen]


def test_context_with_a_budget_equal_to_the_rendered_size_keeps_everything(memory: Memory):
    memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one")
    full = memory.context("Where does Hareesh live?", token_budget=4000)
    exact = memory.context("Where does Hareesh live?", token_budget=full.tokens)
    assert exact.text == full.text


@pytest.mark.parametrize("query", ["🙂🙂", "%_\\", "\u200b\u200b", "a " * 2000, "word " * 1900])
def test_odd_queries_answer_without_errors(memory: Memory, query: str):
    memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one")
    assert isinstance(memory.search(query), list)


def test_a_query_of_only_unknown_words_returns_nothing(memory: Memory):
    for index in range(40):
        memory.remember_fact(f"Person{index}", "city", entity=f"Town{index}", cardinality="one")
    assert memory.search("zzqxv wqpfj") == []


def test_as_of_before_anything_is_empty_for_search(memory: Memory):
    memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one", valid_from=START)
    assert memory.search("where does Hareesh live", as_of=START - timedelta(days=1)) == []


def test_as_of_and_known_at_together_answer_the_past_belief_about_the_past(memory: Memory):
    memory.remember_fact("Hareesh", "lives_in", entity="Pune", cardinality="one", valid_from=START)
    believed = memory.facts(predicate="lives_in")[0].recorded_at
    memory.remember_fact("Hareesh", "lives_in", entity="Goa", cardinality="one", valid_from=START + timedelta(days=5))
    later = START + timedelta(days=10)
    assert _found(memory, "where does Hareesh live", as_of=later, known_at=believed) == ["Pune"]
    assert _found(memory, "where does Hareesh live", as_of=later) == ["Goa"]


def test_search_does_not_cross_projects(runtime):
    with runtime.db.transaction(system=True) as conn:
        first = ensure_project(conn, "iso-" + uuid.uuid4().hex)
        second = ensure_project(conn, "iso-" + uuid.uuid4().hex)
    remember(runtime, first, "lives_in", "Pune", subject="Secretperson")
    from agentmem_server.domain.reads import SearchRequest
    from agentmem_server.services.reads import ReadService
    from agentmem_server.store.log import WriteContext

    hits = ReadService(runtime).search(second, USER, SearchRequest(query="Secretperson"), WriteContext()).hits
    assert hits == []
