from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from agentmem_server.domain.enums import Cardinality, EraseTargetKind
from agentmem_server.domain.erasure import EraseRequest
from agentmem_server.domain.models import TimeFilter
from agentmem_server.domain.reads import SearchHit
from agentmem_server.retrieval.lexical import TermStats
from agentmem_server.retrieval.search import search_facts
from agentmem_server.services.erasure import EraseService
from agentmem_server.services.runtime import Runtime
from agentmem_server.store.log import WriteContext
from agentmem_server.store.scopes import Project, resolve_visible

from .helpers import USER, remember


def _note(runtime: Runtime, project: Project, subject: str, statement: str) -> UUID:
    written = remember(
        runtime, project, "note", value=statement, subject=subject, statement=statement, cardinality=Cardinality.MANY
    )
    return written.facts[0].id


def _visible(runtime: Runtime, project: Project) -> list[UUID]:
    with runtime.db.transaction(project.id) as conn:
        return list(resolve_visible(conn, project, USER, create=True))


def _text_only(runtime: Runtime, project: Project, query: str, k: int) -> list[SearchHit]:
    visible = _visible(runtime, project)
    with runtime.db.snapshot(project.id) as conn:
        return search_facts(
            conn,
            visible=visible,
            query=query,
            time=TimeFilter(),
            k=k,
            model=runtime.embedder.model_id,
            vector=None,
            settings=runtime.settings.retrieval,
            reference_time=datetime.now(UTC),
            numbers_must_match=True,
        )


def test_a_rare_word_outranks_words_most_facts_share(runtime: Runtime, project: Project):
    for index in range(30):
        _note(runtime, project, f"Person {index}", f"Person {index} works at the depot")
    heron = _note(runtime, project, "Hareesh", "spotted a heron by the lake")
    hits = _text_only(runtime, project, "who works at the heron lake", k=3)
    assert hits[0].fact.id == heron


def test_words_most_facts_share_still_narrow_the_rare_word_matches(runtime: Runtime, project: Project):
    for index in range(30):
        _note(runtime, project, f"Person {index}", f"Person {index} works at the depot")
    _note(runtime, project, "Hareesh", "heron seen near the depot gate")
    working = _note(runtime, project, "Mira", "Mira works at the heron sanctuary")
    hits = _text_only(runtime, project, "who works at the heron sanctuary", k=2)
    assert hits[0].fact.id == working


def test_common_words_that_rarely_appear_together_find_the_facts_holding_both(runtime: Runtime, project: Project):
    for index in range(20):
        _note(runtime, project, f"Person {index}", f"Person {index} works at the depot")
        _note(runtime, project, f"Person {index}", f"Person {index} lives near the coast")
    paired = _note(runtime, project, "Hareesh", "Hareesh works near the depot")
    hits = _text_only(runtime, project, "works near", k=5)
    assert [hit.fact.id for hit in hits] == [paired]


def test_common_words_that_usually_appear_together_find_nothing(runtime: Runtime, project: Project):
    for index in range(20):
        _note(runtime, project, f"Person {index}", f"Person {index} works at the depot")
        _note(runtime, project, f"Person {index}", f"Person {index} lives near the coast")
    assert _text_only(runtime, project, "works at", k=5) == []


def test_a_word_missing_from_the_newest_facts_still_finds_older_ones(runtime: Runtime, project: Project):
    old = _note(runtime, project, "Hareesh", "keeps a zephyr kite in the attic")
    for index in range(40):
        _note(runtime, project, f"Person {index}", f"Person {index} likes tea")
    alone = runtime.with_retrieval(text_sample=10)
    hits = _text_only(alone, project, "zephyr kite", k=1)
    assert [hit.fact.id for hit in hits] == [old]


def test_tight_candidate_limits_still_find_the_fact_with_the_rare_word(runtime: Runtime, project: Project):
    for index in range(60):
        _note(runtime, project, f"Person {index}", f"Person {index} works at the depot")
    rare = _note(runtime, project, "Hareesh", "the depot keeper owns a kestrel")
    tight = runtime.with_retrieval(text_sample=20, text_term_candidates=5, candidate_pool=5, link_seed_facts=0)
    hits = _text_only(tight, project, "who works at the depot with a kestrel", k=1)
    assert [hit.fact.id for hit in hits] == [rare]


def test_term_weights_fall_as_a_word_gets_more_common():
    weights = [TermStats("w", docs, 100).weight for docs in (0, 1, 10, 50, 100)]
    assert weights == sorted(weights, reverse=True)
    assert weights[-1] > 0


def test_a_word_counts_as_common_only_above_the_share():
    assert not TermStats("w", 20, 100).is_common(0.2, 30)
    assert TermStats("w", 21, 100).is_common(0.2, 30)
    assert not TermStats("w", 0, 0).is_common(0.2, 30)


def test_no_word_is_common_in_a_sample_too_small_to_judge():
    assert not TermStats("w", 29, 29).is_common(0.2, 30)
    assert TermStats("w", 30, 30).is_common(0.2, 30)


def _terms_of(runtime: Runtime, project: Project, fact_id: UUID) -> list[str]:
    with runtime.db.read(project.id) as conn:
        rows = conn.execute("SELECT term FROM fact_terms WHERE fact_id = %s ORDER BY term", (fact_id,)).fetchall()
    return [row["term"] for row in rows]


def test_every_word_of_a_statement_is_indexed_once(runtime: Runtime, project: Project):
    fact = _note(runtime, project, "Hareesh", "Tea, tea and more TEA at 7")
    assert _terms_of(runtime, project, fact) == ["7", "and", "at", "more", "tea"]


def test_erasing_a_fact_removes_its_indexed_words_and_says_so(runtime: Runtime, project: Project):
    fact = _note(runtime, project, "Hareesh", "my locker code is quokka")
    report = EraseService(runtime).erase(
        project, USER, EraseRequest(target=EraseTargetKind.FACT, fact_id=fact), WriteContext()
    )
    assert report.verified and report.leftover_rows == {}
    assert _terms_of(runtime, project, fact) == []
    assert _text_only(runtime, project, "quokka", k=5) == []
