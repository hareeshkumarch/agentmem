from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from agentmem_server.domain.enums import EpisodeKind, ValueType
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


TWO_NEW = "My sister Priya lives in Chennai, and Priya from work lives in Pune and works at Acme."


def _priya_ids(runtime: Runtime, project: Project) -> set[str]:
    with runtime.db.read(project.id) as conn:
        rows = conn.execute(
            "SELECT e.id FROM entities e JOIN scopes s ON s.id = e.scope_id "
            "WHERE s.project_id = %s AND e.name = 'Priya'",
            (project.id,),
        ).fetchall()
    return {str(row["id"]) for row in rows}


def _two_new_priyas(rules: RuleExtractor, *, is_new: bool = False) -> None:
    rules.rules[TWO_NEW] = lambda _: [
        claim(
            "Priya",
            "lives_in",
            "Chennai",
            "Priya lives in Chennai.",
            TWO_NEW,
            subject_local_ref="N1",
            subject_is_new=is_new,
        ),
        claim(
            "Priya", "lives_in", "Pune", "Priya lives in Pune.", TWO_NEW, subject_local_ref="N2", subject_is_new=is_new
        ),
        claim(
            "Priya", "works_at", "Acme", "Priya works at Acme.", TWO_NEW, subject_local_ref="N2", subject_is_new=is_new
        ),
    ]


def test_two_new_people_with_one_name_in_one_message_stay_apart(runtime, project):
    rules = RuleExtractor()
    _two_new_priyas(rules)
    _ingest(runtime, project, rules, TWO_NEW)
    assert sorted(_homes(runtime, project).values()) == ["Chennai", "Pune"]
    assert len(_priya_ids(runtime, project)) == 2


def test_claims_with_the_same_local_ref_share_one_person(runtime, project):
    rules = RuleExtractor()
    _two_new_priyas(rules)
    _ingest(runtime, project, rules, TWO_NEW)
    [employee] = [fact.subject.id for fact in current(runtime, project, "works_at")]
    homes = {fact.subject.id: fact.object.display for fact in current(runtime, project, "lives_in")}
    assert homes[employee] == "Pune"


def test_the_second_new_namesake_is_flagged_for_review_against_the_first(runtime, project):
    rules = RuleExtractor()
    _two_new_priyas(rules)
    _ingest(runtime, project, rules, TWO_NEW)
    pairs = EntityService(runtime).candidates(project, USER, None)
    assert {str(pair.entity.id) for pair in pairs} | {str(pair.candidate.id) for pair in pairs} == _priya_ids(
        runtime, project
    )


def test_two_new_namesakes_next_to_a_known_one_make_three(runtime, project):
    remember(runtime, project, "lives_in", "Delhi", subject="Priya")
    rules = RuleExtractor()
    _two_new_priyas(rules, is_new=True)
    _ingest(runtime, project, rules, TWO_NEW)
    assert len(_priya_ids(runtime, project)) == 3
    assert sorted(_homes(runtime, project).values()) == ["Chennai", "Delhi", "Pune"]


def test_without_a_new_mark_the_first_local_ref_still_matches_the_known_person(runtime, project):
    remember(runtime, project, "lives_in", "Delhi", subject="Priya")
    [known] = _priya_ids(runtime, project)
    rules = RuleExtractor()
    _two_new_priyas(rules)
    _ingest(runtime, project, rules, TWO_NEW)
    homes = _homes(runtime, project)
    assert homes[known] == "Chennai"
    assert sorted(homes.values()) == ["Chennai", "Pune"]
    assert len(_priya_ids(runtime, project)) == 2


def test_a_local_ref_keeps_subject_and_object_with_one_name_apart(runtime, project):
    text = "Priya the manager mentors Priya the intern."
    rules = RuleExtractor()
    rules.rules[text] = lambda _: [
        claim(
            "Priya",
            "mentors",
            "Priya",
            "Priya mentors Priya.",
            text,
            subject_local_ref="N1",
            object_local_ref="N2",
            cardinality="many",
        )
    ]
    _ingest(runtime, project, rules, text)
    [fact] = current(runtime, project, "mentors")
    assert fact.object.entity is not None and fact.subject.id != fact.object.entity.id


def test_a_local_ref_joins_a_subject_and_a_later_object(runtime, project):
    text = "Priya leads Atlas. Ravi reports to Priya."
    rules = RuleExtractor()
    rules.rules[text] = lambda _: [
        claim("Priya", "leads", "Atlas", "Priya leads Atlas.", text, subject_local_ref="N1"),
        claim("Ravi", "reports_to", "Priya", "Ravi reports to Priya.", text, object_local_ref="N1"),
    ]
    _ingest(runtime, project, rules, text)
    [leads] = current(runtime, project, "leads")
    [reports] = current(runtime, project, "reports_to")
    assert reports.object.entity is not None and reports.object.entity.id == leads.subject.id


def test_without_local_refs_one_name_in_one_message_is_one_person(runtime, project):
    text = "Priya lives in Pune and works at Acme."
    rules = RuleExtractor()
    rules.rules[text] = lambda _: [
        claim("Priya", "lives_in", "Pune", "Priya lives in Pune.", text),
        claim("Priya", "works_at", "Acme", "Priya works at Acme.", text),
    ]
    _ingest(runtime, project, rules, text)
    assert len(_priya_ids(runtime, project)) == 1


def test_a_skipped_claim_leaves_no_person_behind_for_later_claims(runtime, project):
    text = "Priya from work joined. Priya from work lives in Pune."
    rules = RuleExtractor()
    broken = claim("Priya", "joined", "Acme", "Priya joined.", text, subject_local_ref="N1")
    broken = broken.model_copy(update={"value_type": ValueType.STRING, "object_entity": None, "object_value": None})
    rules.rules[text] = lambda _: [
        broken,
        claim("Priya", "lives_in", "Pune", "Priya lives in Pune.", text, subject_local_ref="N1"),
    ]
    result = _ingest(runtime, project, rules, text)
    assert len(result.skipped) == 1
    assert list(_homes(runtime, project).values()) == ["Pune"]
    assert len(_priya_ids(runtime, project)) == 1


def test_a_skipped_new_namesake_claim_leaves_no_person_behind(runtime, project):
    remember(runtime, project, "lives_in", "Delhi", subject="Priya")
    text = "Another Priya joined. That Priya lives in Pune."
    rules = RuleExtractor()
    broken = claim("Priya", "joined", "Acme", "Priya joined.", text, subject_is_new=True)
    broken = broken.model_copy(update={"value_type": ValueType.STRING, "object_entity": None, "object_value": None})
    rules.rules[text] = lambda _: [
        broken,
        claim("Priya", "lives_in", "Pune", "Priya lives in Pune.", text, subject_is_new=True),
    ]
    result = _ingest(runtime, project, rules, text)
    assert len(result.skipped) == 1
    assert sorted(_homes(runtime, project).values()) == ["Delhi", "Pune"]
