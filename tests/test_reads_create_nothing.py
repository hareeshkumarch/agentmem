from __future__ import annotations

from agentmem_server.domain.enums import EraseTargetKind
from agentmem_server.domain.erasure import EraseRequest
from agentmem_server.domain.inputs import EpisodeInput
from agentmem_server.domain.models import ScopeRef
from agentmem_server.domain.reads import ContextRequest, SearchRequest
from agentmem_server.services.changes import ChangeService
from agentmem_server.services.erasure import EraseService
from agentmem_server.services.ingest import IngestService
from agentmem_server.services.reads import ReadService
from agentmem_server.services.runtime import Runtime
from agentmem_server.store.log import WriteContext
from agentmem_server.store.scopes import Project, known_visible

from .helpers import USER, remember

STRANGER = ScopeRef(user="stranger")


def _scopes(runtime: Runtime, project: Project) -> int:
    with runtime.db.read(project.id) as conn:
        row = conn.execute("SELECT count(*) AS n FROM scopes WHERE project_id = %s", (project.id,)).fetchone()
    assert row is not None
    return int(row["n"])


def _exists(runtime: Runtime, project: Project, ref: ScopeRef) -> bool:
    with runtime.db.read(project.id) as conn:
        return known_visible(conn, project, ref) is not None


def _search(runtime: Runtime, project: Project, scope: ScopeRef, query: str) -> list[str]:
    reply = ReadService(runtime).search(project, scope, SearchRequest(query=query), WriteContext())
    return [hit.fact.statement for hit in reply.hits]


def test_searching_for_an_unseen_user_creates_no_scope(runtime: Runtime, project: Project):
    before = _scopes(runtime, project)
    assert _search(runtime, project, STRANGER, "which city is home for me") == []
    assert _scopes(runtime, project) == before and not _exists(runtime, project, STRANGER)


def test_context_for_an_unseen_user_creates_no_scope(runtime: Runtime, project: Project):
    before = _scopes(runtime, project)
    reply = ReadService(runtime).context(
        project, STRANGER, ContextRequest(query="what do I like", token_budget=300), WriteContext()
    )
    assert reply.facts == []
    assert _scopes(runtime, project) == before


def test_changes_for_an_unseen_user_create_no_scope(runtime: Runtime, project: Project):
    before = _scopes(runtime, project)
    page = ChangeService(runtime).since(project, STRANGER, None, 50)
    assert page.changes == []
    assert _scopes(runtime, project) == before


def test_an_unseen_user_still_sees_what_the_whole_project_shares(runtime: Runtime, project: Project):
    remember(runtime, project, "office_in", "Hyderabad", subject="Acme", scope=ScopeRef())
    found = _search(runtime, project, STRANGER, "where is the Acme office")
    assert any("Acme" in statement for statement in found)
    assert not _exists(runtime, project, STRANGER)


def test_an_unseen_user_sees_nothing_another_user_kept(runtime: Runtime, project: Project):
    remember(runtime, project, "lives_in", "Pune", subject="Hareesh")
    assert _search(runtime, project, USER, "where does Hareesh live")
    assert _search(runtime, project, STRANGER, "where does Hareesh live") == []


def test_an_unseen_agent_under_a_known_user_sees_the_users_facts(runtime: Runtime, project: Project):
    remember(runtime, project, "lives_in", "Pune", subject="Hareesh")
    planner = ScopeRef(user="hareesh", agent="planner")
    before = _scopes(runtime, project)
    found = _search(runtime, project, planner, "where does Hareesh live")
    assert any("Pune" in statement for statement in found)
    assert _scopes(runtime, project) == before and not _exists(runtime, project, planner)


def test_a_read_by_an_unseen_user_is_logged_at_the_nearest_scope_that_exists(runtime: Runtime, project: Project):
    reply = ReadService(runtime).search(project, STRANGER, SearchRequest(query="anything"), WriteContext())
    with runtime.db.read(project.id) as conn:
        row = conn.execute("SELECT scope_id FROM reads WHERE id = %s", (reply.read_id,)).fetchone()
    assert row is not None and row["scope_id"] == project.root_scope_id


def test_a_write_after_a_read_creates_the_user_once_and_is_found(runtime: Runtime, project: Project):
    assert _search(runtime, project, STRANGER, "what does the stranger drink") == []
    before = _scopes(runtime, project)
    remember(runtime, project, "drinks", value="filter coffee", subject="Stranger", scope=STRANGER)
    assert _scopes(runtime, project) == before + 1
    assert any("filter coffee" in s for s in _search(runtime, project, STRANGER, "what does the stranger drink"))


def test_runs_are_still_recorded_for_reads_by_unseen_users(runtime: Runtime, project: Project):
    ReadService(runtime).search(project, STRANGER, SearchRequest(query="anything"), WriteContext(run_id="run-unseen"))
    with runtime.db.read(project.id) as conn:
        row = conn.execute(
            "SELECT count(*) AS n FROM runs WHERE project_id = %s AND run_id = 'run-unseen'", (project.id,)
        ).fetchone()
    assert row is not None and row["n"] == 1


def test_erasing_a_user_redacts_reads_made_before_they_existed(runtime: Runtime, project: Project):
    late = ScopeRef(user="late-joiner")
    ReadService(runtime).search(project, late, SearchRequest(query="locker code 9931"), WriteContext())
    IngestService(runtime).ingest(
        project,
        late,
        EpisodeInput(kind="user_message", content="My locker code 9931 is private.", extract=False),
        WriteContext(),
    )
    report = EraseService(runtime).erase(
        project, late, EraseRequest(target=EraseTargetKind.TEXT, text="locker code 9931"), WriteContext()
    )
    assert report.verified, report
    assert report.redacted["reads"] == 1
