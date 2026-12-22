from __future__ import annotations

import pytest
from agentmem_server.domain.enums import Cardinality
from agentmem_server.domain.reads import ContextRequest, SearchHit, SearchRequest
from agentmem_server.retrieval.relevance import Background, background
from agentmem_server.services.reads import ReadService
from agentmem_server.services.runtime import Runtime
from agentmem_server.store.log import WriteContext
from agentmem_server.store.scopes import Project, known_visible
from agentmem_server.store.vector_index import FACT_VECTORS, estimated_rows

from .helpers import USER, remember


def _crowd(runtime: Runtime, project: Project, people: int = 40) -> None:
    companies = ["Northwind", "Contoso", "Globex", "Initech"]
    cities = ["Pune", "Leeds", "Osaka", "Recife"]
    for index in range(people):
        remember(runtime, project, "works_at", companies[index % 4], subject=f"Person {index}")
        remember(runtime, project, "lives_in", cities[index % 4], subject=f"Person {index}")
    with runtime.db.connection(system=True) as conn:
        conn.execute("ANALYZE fact_embeddings")


def _search(runtime: Runtime, project: Project, query: str, k: int = 10) -> list[SearchHit]:
    return ReadService(runtime).search(project, USER, SearchRequest(query=query, k=k), WriteContext()).hits


@pytest.mark.parametrize("query", ["zorblax quintessa flimflam", "qwxv jjkp", "glorp at the zibble", "snarfle wibbet"])
def test_nonsense_finds_nothing(runtime: Runtime, project: Project, query: str):
    _crowd(runtime, project)
    assert _search(runtime, project, query) == []


def test_nonsense_context_holds_no_facts(runtime: Runtime, project: Project):
    _crowd(runtime, project)
    reply = ReadService(runtime).context(
        project, USER, ContextRequest(query="zorblax quintessa flimflam", token_budget=500), WriteContext()
    )
    assert reply.facts == [] and reply.omitted == 0


def test_a_named_person_grounds_a_query_with_nonsense_words(runtime: Runtime, project: Project):
    _crowd(runtime, project)
    hits = _search(runtime, project, "flurble Person 7 zibble")
    assert hits and hits[0].fact.subject.name == "Person 7"


def test_a_real_question_still_ranks_its_answer_first(runtime: Runtime, project: Project):
    _crowd(runtime, project)
    remember(runtime, project, "lives_in", "Hyderabad", subject="Asha Rao")
    hits = _search(runtime, project, "where does Asha Rao live")
    assert hits[0].fact.subject.name == "Asha Rao" and hits[0].fact.object.display == "Hyderabad"


def test_a_misspelt_word_is_still_found_by_meaning(runtime: Runtime, project: Project):
    _crowd(runtime, project)
    remember(runtime, project, "hobby", value="pottery", subject="Hareesh", cardinality=Cardinality.MANY)
    hits = _search(runtime, project, "potery")
    assert [(hit.fact.object.display, hit.matched_by) for hit in hits][:1] == [("pottery", ["vector"])], [
        (hit.fact.statement, hit.score) for hit in hits
    ]


def test_words_that_half_the_memory_shares_single_out_nothing(runtime: Runtime, project: Project):
    _crowd(runtime, project)
    assert _search(runtime, project, "works at") == []


def test_common_words_next_to_a_rare_one_still_rank_its_facts(runtime: Runtime, project: Project):
    _crowd(runtime, project)
    hits = _search(runtime, project, "who works at Northwind")
    assert hits and all(hit.fact.object.display == "Northwind" for hit in hits)


def test_a_small_memory_keeps_its_closest_facts(runtime: Runtime, project: Project):
    remember(runtime, project, "drink", value="black coffee", cardinality=Cardinality.MANY)
    remember(runtime, project, "drink", value="green tea", cardinality=Cardinality.MANY)
    assert len(_search(runtime, project, "zorblax")) == 2


def test_the_cutoff_can_be_turned_off(runtime: Runtime, project: Project):
    _crowd(runtime, project, people=20)
    assert _search(runtime.with_retrieval(relevance_null_sample=0), project, "zorblax quintessa flimflam")


def test_a_stricter_false_hit_rate_never_returns_more(runtime: Runtime, project: Project):
    _crowd(runtime, project)
    remember(runtime, project, "hobby", value="pottery", subject="Hareesh", cardinality=Cardinality.MANY)
    loose = _search(runtime.with_retrieval(relevance_false_hits=5.0), project, "potery wheel", k=50)
    strict = _search(runtime.with_retrieval(relevance_false_hits=0.0001), project, "potery wheel", k=50)
    assert {hit.fact.id for hit in strict} <= {hit.fact.id for hit in loose}


def test_the_floor_needs_enough_background():
    assert Background(mean=0.1, spread=0.05, size=29, searched=1000).floor(0.05, 30) is None
    assert Background(mean=0.1, spread=0.05, size=30, searched=1000).floor(0.05, 30) is not None


def test_the_floor_rises_with_the_number_of_facts_searched():
    small = Background(mean=0.1, spread=0.05, size=100, searched=1_000).floor(0.05, 30)
    large = Background(mean=0.1, spread=0.05, size=100, searched=1_000_000).floor(0.05, 30)
    assert small is not None and large is not None and 0.1 < small < large


def test_the_floor_is_the_mean_when_the_background_does_not_vary():
    assert Background(mean=0.3, spread=0.0, size=50, searched=50).floor(0.05, 30) == pytest.approx(0.3)


def test_a_huge_false_hit_rate_never_drops_below_the_mean():
    floor = Background(mean=0.2, spread=0.1, size=50, searched=50).floor(1000.0, 30)
    assert floor == pytest.approx(0.2)


def test_other_projects_facts_do_not_raise_a_small_projects_floor(runtime: Runtime, project: Project):
    _crowd(runtime, project)
    vector = runtime.embedder.embed(["potery"])[0]
    with runtime.db.connection(project.id) as conn:
        visible = known_visible(conn, project, USER)
        assert visible is not None
        found = background(conn, visible, runtime.embedder.model_id, vector, sample=200)
    assert found.size == 80 and found.searched == 80


def test_a_full_background_sample_falls_back_to_the_table_estimate(runtime: Runtime, project: Project):
    _crowd(runtime, project)
    vector = runtime.embedder.embed(["potery"])[0]
    with runtime.db.connection(project.id) as conn:
        visible = known_visible(conn, project, USER)
        assert visible is not None
        found = background(conn, visible, runtime.embedder.model_id, vector, sample=50)
        estimate = estimated_rows(conn, FACT_VECTORS)
    assert found.size == 50 and found.searched == estimate
