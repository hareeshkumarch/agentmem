from __future__ import annotations

from datetime import timedelta

from agentmem_server.domain.enums import Cardinality
from agentmem_server.domain.inputs import CorrectionInput, ObjectInput, RetractionInput
from agentmem_server.domain.models import ScopeRef, TimeFilter
from agentmem_server.domain.reads import SearchRequest
from agentmem_server.services.reads import ReadService
from agentmem_server.services.writes import WriteService
from agentmem_server.store.log import WriteContext

from .helpers import USER, current, db_now, displays, remember


def test_future_dated_value_does_not_replace_today(runtime, project):
    now = db_now(runtime)
    remember(runtime, project, "lives_in", "Goa", start=now - timedelta(days=30))
    remember(runtime, project, "lives_in", "Pune", start=now + timedelta(days=30))
    assert displays(current(runtime, project, "lives_in")) == ["Goa"]
    later = TimeFilter(as_of=now + timedelta(days=31))
    assert displays(current(runtime, project, "lives_in", later)) == ["Pune"]


def test_retract_then_assert_again(runtime, project):
    first = remember(runtime, project, "works_at", "Acme")
    WriteService(runtime).retract(project, USER, first.facts[0].id, RetractionInput(reason="wrong"), WriteContext())
    assert displays(current(runtime, project, "works_at")) == []
    remember(runtime, project, "works_at", "Acme")
    assert displays(current(runtime, project, "works_at")) == ["Acme"]


def test_negation_removes_one_value_of_many(runtime, project):
    remember(runtime, project, "speaks", "Telugu", cardinality=Cardinality.MANY)
    remember(runtime, project, "speaks", "Hindi", cardinality=Cardinality.MANY)
    remember(runtime, project, "speaks", "Hindi", cardinality=Cardinality.MANY, negate=True)
    assert displays(current(runtime, project, "speaks")) == ["Telugu"]


def test_same_moment_conflict_is_stable(runtime, project):
    now = db_now(runtime)
    remember(runtime, project, "lives_in", "Goa", start=now - timedelta(days=1))
    remember(runtime, project, "lives_in", "Pune", start=now - timedelta(days=1))
    facts = current(runtime, project, "lives_in")
    assert {(fact.object.display, fact.status.value) for fact in facts} == {("Goa", "asserted"), ("Pune", "contested")}


def test_names_differing_in_case_and_spacing_are_one_entity(runtime, project):
    remember(runtime, project, "lives_in", "Goa", subject="Lena  Novak")
    remember(runtime, project, "works_at", "Acme", subject="lena novak")
    subjects = {
        fact.subject.id for fact in current(runtime, project, "lives_in") + current(runtime, project, "works_at")
    }
    assert len(subjects) == 1


def test_correct_then_retract_leaves_nothing(runtime, project):
    wrote = remember(runtime, project, "works_at", "Acme")
    service = WriteService(runtime)
    fixed = service.correct(
        project, USER, wrote.facts[0].id, CorrectionInput(object=ObjectInput(entity="Globex")), WriteContext()
    )
    assert displays(current(runtime, project, "works_at")) == ["Globex"]
    result_id = fixed.changes[0].result_fact_id
    assert result_id is not None
    service.retract(project, USER, result_id, RetractionInput(reason="left"), WriteContext())
    assert displays(current(runtime, project, "works_at")) == []


def test_search_finds_the_exact_numbered_name_first(runtime, project):
    remember(runtime, project, "capacity", value=40, subject="Room 101")
    remember(runtime, project, "capacity", value=12, subject="Room 102")
    hits = (
        ReadService(runtime).search(project, USER, SearchRequest(query="Room 101 capacity", k=5), WriteContext()).hits
    )
    assert hits[0].fact.subject.name == "Room 101"


def test_user_scope_value_shadows_nothing_in_other_users(runtime, project):
    other = ScopeRef(user="someone-else")
    remember(runtime, project, "lives_in", "Goa")
    remember(runtime, project, "lives_in", "Pune", scope=other)
    assert displays(current(runtime, project, "lives_in")) == ["Goa"]
    assert displays(current(runtime, project, "lives_in", scope=other)) == ["Pune"]


def test_negating_the_single_current_value_leaves_none(runtime, project):
    now = db_now(runtime)
    remember(runtime, project, "lives_in", "Goa", start=now - timedelta(days=10))
    remember(runtime, project, "lives_in", "Goa", start=now - timedelta(days=1), negate=True)
    assert displays(current(runtime, project, "lives_in")) == []
    earlier = TimeFilter(as_of=now - timedelta(days=5))
    assert displays(current(runtime, project, "lives_in", earlier)) == ["Goa"]


def test_retracting_an_old_version_does_not_bring_it_back(runtime, project):
    now = db_now(runtime)
    old = remember(runtime, project, "lives_in", "Goa", start=now - timedelta(days=10))
    remember(runtime, project, "lives_in", "Pune", start=now - timedelta(days=2))
    old_id = old.changes[0].result_fact_id
    assert old_id is not None
    history = current(runtime, project, "lives_in", TimeFilter(include_history=True))
    closed = [fact for fact in history if fact.object.display == "Goa"]
    assert closed and all(fact.valid_to is not None for fact in closed)
    WriteService(runtime).retract(
        project, USER, closed[0].id, RetractionInput(reason="never lived there"), WriteContext()
    )
    assert displays(current(runtime, project, "lives_in")) == ["Pune"]
    past = TimeFilter(as_of=now - timedelta(days=5))
    assert displays(current(runtime, project, "lives_in", past)) == []


def test_late_news_for_a_many_valued_predicate(runtime, project):
    now = db_now(runtime)
    remember(runtime, project, "visited", "Osaka", cardinality=Cardinality.MANY, start=now - timedelta(days=1))
    remember(runtime, project, "visited", "Lisbon", cardinality=Cardinality.MANY, start=now - timedelta(days=90))
    assert displays(current(runtime, project, "visited")) == ["Lisbon", "Osaka"]


def test_parallel_writers_leave_one_current_value(runtime, project):
    from concurrent.futures import ThreadPoolExecutor

    now = db_now(runtime)
    cities = ["Goa", "Pune", "Delhi", "Agra", "Kochi", "Surat"]

    def write(index: int) -> None:
        remember(runtime, project, "lives_in", cities[index], start=now - timedelta(minutes=60 - index))

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(write, range(len(cities))))
    asserted = [fact for fact in current(runtime, project, "lives_in") if fact.status.value == "asserted"]
    assert displays(asserted) == ["Surat"]
    history = current(runtime, project, "lives_in", TimeFilter(include_history=True))
    assert sorted(fact.object.display for fact in history if fact.status.value == "asserted") == sorted(cities)


def test_parallel_identical_writes_make_one_fact(runtime, project):
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(lambda _: remember(runtime, project, "works_at", "Acme", subject="Ravi Kumar"), range(6)))
    facts = current(runtime, project, "works_at")
    assert len(facts) == 1
    assert facts[0].object.display == "Acme"
    subjects = {fact.subject.id for fact in current(runtime, project, "works_at", TimeFilter(include_history=True))}
    assert len(subjects) == 1


def test_parallel_new_names_resolve_to_one_entity(runtime, project):
    from concurrent.futures import ThreadPoolExecutor

    predicates = ["likes_tea", "likes_coffee", "likes_chess", "likes_go"]
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda name: remember(runtime, project, name, value=True, subject="Meera Iyer"), predicates))
    subjects = {fact.subject.id for name in predicates for fact in current(runtime, project, name)}
    assert len(subjects) == 1


def test_context_marks_the_disputed_value_not_the_held_one(runtime, project):
    from agentmem_server.domain.reads import ContextRequest

    now = db_now(runtime)
    remember(runtime, project, "lives_in", "Goa", start=now - timedelta(days=1))
    clash = remember(runtime, project, "lives_in", "Pune", start=now - timedelta(days=1))
    assert "equal or higher trust" in clash.changes[0].explanation
    text = (
        ReadService(runtime)
        .context(project, USER, ContextRequest(query="where does Hareesh live", token_budget=500), WriteContext())
        .text
    )
    lines = {line.split(" (")[0]: line for line in text.splitlines() if line.startswith("- ")}
    pune = next(line for key, line in lines.items() if "Pune" in key)
    goa = next(line for key, line in lines.items() if "Goa" in key)
    assert "disputed" in pune
    assert "disputed" not in goa


def test_an_early_ending_bounds_a_value_that_arrives_later(runtime, project):
    now = db_now(runtime)
    ended = remember(runtime, project, "works_at", "Acme", start=now - timedelta(days=10), negate=True)
    assert ended.changes[0].rule == "negate_unmatched"
    remember(runtime, project, "works_at", "Acme", start=now - timedelta(days=40))
    assert displays(current(runtime, project, "works_at")) == []
    assert displays(current(runtime, project, "works_at", TimeFilter(as_of=now - timedelta(days=20)))) == ["Acme"]
    ending_id = ended.changes[0].result_fact_id
    assert ending_id is not None
    WriteService(runtime).retract(project, USER, ending_id, RetractionInput(reason="mistake"), WriteContext())
    remember(runtime, project, "works_at", "Acme", start=now - timedelta(days=5))
    assert displays(current(runtime, project, "works_at")) == ["Acme"]


def test_an_undated_fact_is_not_claimed_before_it_was_first_seen(runtime, project):
    before = db_now(runtime)
    remember(runtime, project, "nickname", value="Harry")
    assert displays(current(runtime, project, "nickname")) == ["Harry"]
    assert current(runtime, project, "nickname", TimeFilter(as_of=before - timedelta(seconds=1))) == []


def test_a_later_message_that_dates_a_change_earlier_still_wins(runtime, project):
    remember(runtime, project, "reports_to", "Ravi")
    remember(runtime, project, "reports_to", "Rahul", start=db_now(runtime) - timedelta(days=30))
    assert displays(current(runtime, project, "reports_to")) == ["Rahul"]


def test_an_undated_fact_that_ended_before_it_was_mentioned_keeps_an_open_start(runtime, project):
    remember(runtime, project, "lives_in", "Pune")
    moved = db_now(runtime) - timedelta(days=30)
    remember(runtime, project, "lives_in", "Hyderabad", start=moved)
    earlier = TimeFilter(as_of=moved - timedelta(days=30))
    assert displays(current(runtime, project, "lives_in", earlier)) == ["Pune"]
