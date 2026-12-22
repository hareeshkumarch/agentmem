from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from agentmem_server.domain.enums import EpisodeKind
from agentmem_server.domain.inputs import EpisodeInput
from agentmem_server.domain.models import WriteResult
from agentmem_server.extraction.base import ExtractedClaim, ExtractionRequest
from agentmem_server.services.entities import EntityService
from agentmem_server.services.ingest import IngestService
from agentmem_server.services.runtime import Runtime
from agentmem_server.store.log import WriteContext
from agentmem_server.store.scopes import Project

from .helpers import USER, claim, current, remember

Rule = Callable[[ExtractionRequest], list[ExtractedClaim]]


class RuleExtractor:
    def __init__(self) -> None:
        self.rules: dict[str, Rule] = {}

    @property
    def version(self) -> str:
        return "rule-test/1"

    def extract(self, request: ExtractionRequest) -> list[ExtractedClaim]:
        rule = self.rules.get(request.content)
        return rule(request) if rule is not None else []


def _ingest(runtime: Runtime, project: Project, rules: RuleExtractor, text: str) -> WriteResult:
    service = IngestService(
        Runtime(
            db=runtime.db,
            settings=runtime.settings,
            embedder=runtime.embedder,
            extractor=rules,
            counter=runtime.counter,
            vector_indexes=runtime.vector_indexes,
        )
    )
    data = EpisodeInput(kind=EpisodeKind.USER_MESSAGE, content=text, author="Hareesh", occurred_at=datetime.now(UTC))
    return service.ingest(project, USER, data, WriteContext())


def _ref_of(request: ExtractionRequest, name: str, holding: str) -> str:
    return next(fact.subject_ref for fact in request.related_facts if fact.subject == name and fact.value == holding)


def _homes(runtime: Runtime, project: Project) -> dict[str, str]:
    return {str(fact.subject.id): fact.object.display for fact in current(runtime, project, "lives_in")}


SISTER = "My sister Priya lives in Chennai."
COLLEAGUE = "Priya from the analytics team lives in Pune and works at Acme."


def _two_priyas(runtime: Runtime, project: Project, rules: RuleExtractor) -> None:
    rules.rules[SISTER] = lambda _: [claim("Priya", "lives_in", "Chennai", "Priya lives in Chennai.", SISTER)]
    rules.rules[COLLEAGUE] = lambda _: [
        claim("Priya", "lives_in", "Pune", "Priya lives in Pune.", COLLEAGUE, subject_is_new=True),
        claim("Priya", "works_at", "Acme", "Priya works at Acme.", COLLEAGUE, subject_is_new=True),
    ]
    _ingest(runtime, project, rules, SISTER)
    _ingest(runtime, project, rules, COLLEAGUE)


def test_a_namesake_marked_new_is_kept_apart_and_flagged_for_review(runtime, project):
    rules = RuleExtractor()
    _two_priyas(runtime, project, rules)
    assert sorted(_homes(runtime, project).values()) == ["Chennai", "Pune"]
    colleague = next(fact.subject.id for fact in current(runtime, project, "works_at"))
    pune = next(fact.subject.id for fact in current(runtime, project, "lives_in") if fact.object.display == "Pune")
    assert colleague == pune
    pairs = EntityService(runtime).candidates(project, USER, None)
    assert [(pair.entity.id, pair.candidate.name) for pair in pairs] == [(colleague, "Priya")]


def test_a_reference_reaches_the_namesake_the_episode_means(runtime, project):
    rules = RuleExtractor()
    _two_priyas(runtime, project, rules)
    moved = "My sister Priya moved to Bangalore."
    rules.rules[moved] = lambda request: [
        claim(
            "Priya",
            "lives_in",
            "Bangalore",
            "Priya lives in Bangalore.",
            moved,
            subject_ref=_ref_of(request, "Priya", "Chennai"),
        )
    ]
    before = _homes(runtime, project)
    _ingest(runtime, project, rules, moved)
    after = _homes(runtime, project)
    assert after.keys() == before.keys()
    assert sorted(after.values()) == ["Bangalore", "Pune"]


def test_an_unknown_reference_skips_the_claim_and_says_why(runtime, project):
    rules = RuleExtractor()
    text = "Priya lives in Delhi."
    rules.rules[text] = lambda _: [
        claim("Priya", "lives_in", "Delhi", "Priya lives in Delhi.", text, subject_ref="E99")
    ]
    result = _ingest(runtime, project, rules, text)
    assert result.changes == []
    assert any("E99" in note for note in result.skipped)
    assert current(runtime, project, "lives_in") == []


def test_a_reference_to_an_entity_merged_meanwhile_lands_on_the_survivor(runtime, project):
    remember(runtime, project, "lives_in", "Chennai", subject="Priya")
    remember(runtime, project, "works_at", "Acme", subject="Priya Sharma")
    source = next(fact.subject.id for fact in current(runtime, project, "lives_in"))
    target = next(fact.subject.id for fact in current(runtime, project, "works_at"))
    rules = RuleExtractor()
    text = "Priya moved to Mysuru."

    def merge_then_refer(request: ExtractionRequest) -> list[ExtractedClaim]:
        ref = _ref_of(request, "Priya", "Chennai")
        EntityService(runtime).merge(project, USER, source, target, WriteContext())
        return [claim("Priya", "lives_in", "Mysuru", "Priya lives in Mysuru.", text, subject_ref=ref)]

    rules.rules[text] = merge_then_refer
    _ingest(runtime, project, rules, text)
    assert {fact.subject.id: fact.object.display for fact in current(runtime, project, "lives_in")} == {
        target: "Mysuru"
    }
