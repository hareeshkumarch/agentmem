from __future__ import annotations

import unicodedata
from datetime import UTC, datetime, timedelta

import pytest
from agentmem_server.domain.enums import Cardinality, DisplayStatus, EraseTargetKind
from agentmem_server.domain.erasure import EraseRequest
from agentmem_server.domain.errors import ValidationFailedError
from agentmem_server.domain.inputs import EpisodeInput, PredicateInput
from agentmem_server.domain.models import ScopeRef, TimeFilter
from agentmem_server.domain.reads import ContextRequest, SearchRequest
from agentmem_server.retrieval.search import query_terms
from agentmem_server.services.erasure import EraseService
from agentmem_server.services.ingest import IngestService
from agentmem_server.services.inspection import InspectService
from agentmem_server.services.predicates import PredicateService
from agentmem_server.services.reads import ReadService
from agentmem_server.store.log import WriteContext

from .helpers import USER, current, displays, remember

DEC2 = datetime(2026, 12, 2, tzinfo=UTC)


def test_search_finds_by_entity_text_and_vector(runtime, project):
    remember(runtime, project, "lives_in", "Pune")
    remember(runtime, project, "lives_in", "Hyderabad", start=DEC2)
    remember(runtime, project, "works_at", "Express Analytics")
    hits = ReadService(runtime).search(project, USER, SearchRequest(query="where does Hareesh live?"), WriteContext())
    statements = [hit.fact.statement for hit in hits.hits]
    assert "Hareesh lives in Hyderabad" in statements
    assert "Hareesh lives in Pune" not in statements
    top = hits.hits[0]
    assert top.fact.predicate == "lives_in"
    assert set(top.matched_by) >= {"text", "entity"}


def test_search_as_of_returns_past_value(runtime, project):
    remember(runtime, project, "lives_in", "Pune")
    remember(runtime, project, "lives_in", "Hyderabad", start=DEC2)
    hits = ReadService(runtime).search(
        project,
        USER,
        SearchRequest(query="lives in", time=TimeFilter(as_of=datetime(2026, 11, 1, tzinfo=UTC))),
        WriteContext(),
    )
    assert [hit.fact.object.display for hit in hits.hits if hit.fact.predicate == "lives_in"] == ["Pune"]


def test_context_respects_budget_and_notes_change(runtime, project):
    remember(runtime, project, "lives_in", "Pune")
    recent = datetime.now(UTC) - timedelta(days=2)
    remember(runtime, project, "lives_in", "Hyderabad", start=recent)
    for index in range(30):
        remember(runtime, project, "likes", value=f"topic number {index}", cardinality=Cardinality.MANY)
    service = ReadService(runtime)
    big = service.context(
        project, USER, ContextRequest(query="where does Hareesh live", token_budget=5000), WriteContext()
    )
    assert "changed from Pune" in big.text
    small = service.context(
        project, USER, ContextRequest(query="where does Hareesh live", token_budget=200), WriteContext()
    )
    assert 0 < small.tokens <= 200
    assert small.omitted > 0
    assert len(small.facts) < len(big.facts)


def test_reads_are_logged_per_step(runtime, project):
    ctx = WriteContext(run_id="run-x", step=1)
    remember(runtime, project, "lives_in", "Pune", ctx=ctx)
    ReadService(runtime).search(project, USER, SearchRequest(query="where"), WriteContext(run_id="run-x", step=2))
    remember(runtime, project, "lives_in", "Hyderabad", start=DEC2, ctx=WriteContext(run_id="run-x", step=3))
    inspect = InspectService(runtime)
    step2 = inspect.step(project, "run-x", 2)
    assert step2.steps == [1, 2, 3]
    assert displays([fact for fact in step2.known if fact.predicate == "lives_in"]) == ["Pune"]
    assert len(step2.reads) == 1 and step2.reads[0].query == "where"
    step3 = inspect.step(project, "run-x", 3)
    assert displays([fact for fact in step3.known if fact.predicate == "lives_in"]) == ["Hyderabad"]
    assert "Hyderabad" in displays(step3.added)
    assert "Pune" in displays(step3.removed)
    assert [run.run_id for run in inspect.runs(project, 10)] == ["run-x"]


def test_fact_history_and_timeline(runtime, project):
    first = remember(runtime, project, "lives_in", "Pune")
    remember(runtime, project, "lives_in", "Hyderabad", start=DEC2)
    fact_id = first.changes[0].result_fact_id
    assert fact_id is not None
    inspect = InspectService(runtime)
    history = inspect.fact_history(project, USER, fact_id)
    assert len(history.versions) == 2
    assert {op.kind for op in history.operations} >= {"add", "supersede"}
    subject = history.versions[0].subject.id
    timeline = inspect.entity_timeline(project, USER, subject)
    assert {fact.object.display for fact in timeline.facts} == {"Pune", "Hyderabad"}
    provenance = inspect.provenance(project, USER, fact_id)
    assert provenance.episodes[0].content == "Hareesh lives in Pune"


def test_ttl_expiry(runtime, project):
    PredicateService(runtime).register(
        project, PredicateInput(name="working_on", cardinality=Cardinality.MANY, ttl_seconds=86400), WriteContext()
    )
    remember(
        runtime,
        project,
        "working_on",
        value="old launch",
        cardinality=None,
        start=datetime.now(UTC) - timedelta(days=5),
    )
    remember(runtime, project, "working_on", value="fresh launch", cardinality=None)
    with runtime.db.transaction(project.id) as conn:
        conn.execute(
            "UPDATE facts SET last_confirmed_at = now() - interval '3 days' "
            "WHERE project_id = %s AND object_value #>> '{}' = 'old launch'",
            (project.id,),
        )
    ReadService(runtime).search(project, USER, SearchRequest(query="working on"), WriteContext())
    assert displays(current(runtime, project, "working_on")) == ["fresh launch"]
    expired = current(runtime, project, "working_on", TimeFilter(include_history=True))
    assert {fact.object.display: fact.display_status for fact in expired}["old launch"] is DisplayStatus.EXPIRED


def test_erase_fact_removes_everything_and_verifies(runtime, project):
    remember(runtime, project, "home_address", value="12 Baker Street")
    remember(runtime, project, "lives_in", "Pune")
    ctx = WriteContext(run_id="r", step=1)
    hits = ReadService(runtime).search(project, USER, SearchRequest(query="12 Baker Street"), ctx)
    target = next(hit.fact for hit in hits.hits if hit.fact.predicate == "home_address")
    service = EraseService(runtime)
    preview = service.preview(project, USER, EraseRequest(target=EraseTargetKind.FACT, fact_id=target.id))
    assert [fact.statement for fact in preview.facts] == [target.statement]
    assert preview.reads_to_redact == 1
    report = service.erase(project, USER, EraseRequest(target=EraseTargetKind.FACT, fact_id=target.id), ctx)
    assert report.verified, report
    assert report.deleted["facts"] == 1 and report.deleted["episodes"] == 1
    assert current(runtime, project, "home_address", TimeFilter(include_history=True)) == []
    with runtime.db.read(project.id) as conn:
        leftovers = conn.execute(
            "SELECT (SELECT count(*) FROM reads WHERE project_id = %(p)s AND query ILIKE '%%baker%%') AS reads, "
            "(SELECT count(*) FROM episodes e JOIN scopes s ON s.id = e.scope_id "
            " WHERE s.project_id = %(p)s AND content ILIKE '%%baker%%') AS episodes",
            {"p": project.id},
        ).fetchone()
    assert leftovers == {"reads": 0, "episodes": 0}
    assert displays(current(runtime, project, "lives_in")) == ["Pune"]
    assert service.get_report(project, report.erasure_id).verified


def test_erase_all_versions_of_a_lineage(runtime, project):
    first = remember(runtime, project, "lives_in", "Pune")
    remember(runtime, project, "lives_in", "Hyderabad", start=DEC2)
    fact_id = first.changes[0].result_fact_id
    assert fact_id is not None
    report = EraseService(runtime).erase(
        project, USER, EraseRequest(target=EraseTargetKind.FACT, fact_id=fact_id), WriteContext()
    )
    assert report.verified
    assert report.deleted["facts"] == 2
    history = current(runtime, project, "lives_in", TimeFilter(include_history=True))
    assert displays(history) == ["Hyderabad"]
    timeline = InspectService(runtime).entity_timeline(project, USER, history[0].subject.id)
    assert len(timeline.tombstones) == 2


def test_erase_entity_cascades(runtime, project):
    remember(runtime, project, "sister", "Priya", cardinality=Cardinality.MANY)
    remember(runtime, project, "lives_in", "Chennai", subject="Priya")
    remember(runtime, project, "lives_in", "Pune")
    priya = current(runtime, project, "sister")[0].object.entity
    assert priya is not None
    report = EraseService(runtime).erase(
        project, USER, EraseRequest(target=EraseTargetKind.ENTITY, entity_id=priya.id), WriteContext()
    )
    assert report.verified, report
    assert report.deleted["facts"] == 2
    assert current(runtime, project, "sister") == []
    assert displays(current(runtime, project, "lives_in")) == ["Pune"]


def test_erase_text_redacts_shared_episode(runtime, project):
    IngestService(runtime).ingest(
        project,
        USER,
        EpisodeInput(kind="user_message", content="My locker code is 4417 and I like jazz.", extract=False),
        WriteContext(),
    )
    report = EraseService(runtime).erase(
        project, USER, EraseRequest(target=EraseTargetKind.TEXT, text="locker code is 4417"), WriteContext()
    )
    assert report.verified
    assert report.redacted["episodes"] == 1
    with runtime.db.read(project.id) as conn:
        row = conn.execute(
            "SELECT e.content FROM episodes e JOIN scopes s ON s.id = e.scope_id WHERE s.project_id = %s",
            (project.id,),
        ).fetchone()
    assert row is not None
    assert "4417" not in row["content"] and row["content"].endswith("and I like jazz.")


def test_erase_text_needs_minimum_length(runtime, project):
    remember(runtime, project, "lives_in", "Pune")
    with pytest.raises(ValidationFailedError):
        EraseService(runtime).preview(project, USER, EraseRequest(target=EraseTargetKind.TEXT, text="ab"))


def test_erase_scope_removes_subtree_only(runtime, project):
    session = ScopeRef(user="hareesh", agent="bot", session="s1")
    remember(runtime, project, "mood", value="tired", scope=session)
    remember(runtime, project, "lives_in", "Pune")
    report = EraseService(runtime).erase(project, session, EraseRequest(target=EraseTargetKind.SCOPE), WriteContext())
    assert report.verified
    assert report.deleted["scopes"] == 1
    assert displays(current(runtime, project, "lives_in")) == ["Pune"]
    with runtime.db.read(project.id) as conn:
        count = conn.execute(
            "SELECT count(*) AS n FROM facts WHERE project_id = %s AND predicate = 'mood'", (project.id,)
        ).fetchone()
    assert count == {"n": 0}


def test_value_left_elsewhere_is_reported_as_advisory(runtime, project):
    first = remember(runtime, project, "pin", value="9931")
    remember(runtime, project, "note", value="remember pin 9931 for the gate", cardinality=Cardinality.MANY)
    fact_id = first.changes[0].result_fact_id
    assert fact_id is not None
    report = EraseService(runtime).erase(
        project, USER, EraseRequest(target=EraseTargetKind.FACT, fact_id=fact_id), WriteContext()
    )
    assert report.verified
    assert report.advisory_hits >= 1


def test_verification_fails_when_copy_survives_in_subscope(runtime, project):
    ingest = IngestService(runtime)
    text = "The vault combination is 31-41-59."
    ingest.ingest(project, USER, EpisodeInput(kind="user_message", content=text, extract=False), WriteContext())
    ingest.ingest(
        project,
        ScopeRef(user="hareesh", agent="bot"),
        EpisodeInput(kind="user_message", content=text, extract=False),
        WriteContext(),
    )
    episode_id = _episode_with(runtime, project, "vault", scope_kind="user")
    report = EraseService(runtime).erase(
        project, USER, EraseRequest(target=EraseTargetKind.EPISODE, episode_id=episode_id), WriteContext()
    )
    assert report.verified is False
    assert any(probe.hits.get("episodes") for probe in report.probes)


def _episode_with(runtime, project, needle: str, scope_kind: str = "user"):
    with runtime.db.read(project.id) as conn:
        row = conn.execute(
            "SELECT e.id FROM episodes e JOIN scopes s ON s.id = e.scope_id "
            "WHERE s.project_id = %s AND strpos(e.content, %s) > 0 AND s.kind = %s",
            (project.id, needle, scope_kind),
        ).fetchone()
    assert row is not None
    return row["id"]


def fullwidth(text: str) -> str:
    return "".join(chr(ord(char) + 0xFEE0) if "!" <= char <= "~" else char for char in text)


@pytest.mark.parametrize(
    ("stored", "asked"),
    [
        (unicodedata.normalize("NFD", "José Álvarez"), unicodedata.normalize("NFC", "josé álvarez")),
        (unicodedata.normalize("NFC", "José Álvarez"), unicodedata.normalize("NFD", "JOSÉ ÁLVAREZ")),
        ("Hauptstraße 12", "HAUPTSTRASSE 12"),
        (fullwidth("Blue Ridge"), "Blue Ridge"),
    ],
)
def test_erase_text_finds_every_unicode_spelling(runtime, project, stored: str, asked: str):
    IngestService(runtime).ingest(
        project,
        USER,
        EpisodeInput(kind="user_message", content=f"My contact is {stored}, call soon.", extract=False),
        WriteContext(),
    )
    remember(runtime, project, "contact", value=f"{stored} on weekdays")
    report = EraseService(runtime).erase(
        project, USER, EraseRequest(target=EraseTargetKind.TEXT, text=asked), WriteContext()
    )
    assert report.verified, report
    assert report.redacted["episodes"] == 1
    with runtime.db.read(project.id) as conn:
        content = conn.execute("SELECT content FROM episodes WHERE project_id = %s", (project.id,)).fetchone()
        facts = conn.execute(
            "SELECT count(*) AS n FROM facts WHERE project_id = %s AND predicate = 'contact'", (project.id,)
        ).fetchone()
    assert content is not None and stored not in content["content"]
    assert content["content"].startswith("My contact is ") and content["content"].endswith(", call soon.")
    assert facts == {"n": 0}


def test_names_in_different_unicode_forms_are_one_entity(runtime, project):
    remember(runtime, project, "colleague", unicodedata.normalize("NFC", "José"), cardinality=Cardinality.MANY)
    remember(runtime, project, "colleague", unicodedata.normalize("NFD", "José"), cardinality=Cardinality.MANY)
    remember(runtime, project, "colleague", fullwidth("Jos") + "é", cardinality=Cardinality.MANY)
    assert len(current(runtime, project, "colleague")) == 1


def test_search_matches_words_in_any_unicode_form(runtime, project):
    remember(runtime, project, "street", value=unicodedata.normalize("NFD", "Café Müller, Hauptstraße"))
    reads = ReadService(runtime)
    for asked in ["café", unicodedata.normalize("NFD", "MÜLLER"), "hauptstraße", fullwidth("CAFE") + "\u0301"]:
        with runtime.db.read(project.id) as conn:
            assert query_terms(conn, asked)
        hits = reads.search(project, USER, SearchRequest(query=asked), WriteContext()).hits
        assert hits and "text" in hits[0].matched_by, asked
