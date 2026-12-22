from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from agentmem_server.db.pool import Connection, fetch_one
from agentmem_server.domain.enums import ScopeKind
from agentmem_server.domain.errors import NotFoundError, ValidationFailedError
from agentmem_server.domain.models import ScopeRef, ScopeView


@dataclass(frozen=True)
class Project:
    id: UUID
    name: str
    root_scope_id: UUID


def ensure_project(conn: Connection, name: str) -> Project:
    clean = name.strip()
    if not clean:
        raise ValidationFailedError("project name cannot be empty")
    conn.execute("INSERT INTO projects (name) VALUES (%s) ON CONFLICT (name) DO NOTHING", (clean,))
    row = conn.execute("SELECT id, name FROM projects WHERE name = %s", (clean,)).fetchone()
    if row is None:
        raise NotFoundError("project could not be created")
    project_id: UUID = row["id"]
    use_project(conn, project_id)
    conn.execute(
        "INSERT INTO scopes (project_id, kind, parent_id, name) VALUES (%s, 'project', NULL, %s) "
        "ON CONFLICT DO NOTHING",
        (project_id, clean),
    )
    return load_project(conn, project_id)


def use_project(conn: Connection, project_id: UUID) -> None:
    conn.execute("SELECT set_config('agentmem.project_id', %s, true)", (str(project_id),))


def load_project(conn: Connection, project_id: UUID) -> Project:
    use_project(conn, project_id)
    row = conn.execute(
        "SELECT p.id, p.name, s.id AS root_scope_id FROM projects p "
        "JOIN scopes s ON s.project_id = p.id AND s.kind = 'project' WHERE p.id = %s",
        (project_id,),
    ).fetchone()
    if row is None:
        raise NotFoundError("project not found")
    return Project(id=row["id"], name=row["name"], root_scope_id=row["root_scope_id"])


_WALK = (
    "WITH RECURSIVE wanted AS ("
    " SELECT w.kind, w.name, w.n FROM unnest(%s::scope_kind[], %s::text[]) WITH ORDINALITY AS w(kind, name, n)"
    "), walk AS ("
    " SELECT %s::uuid AS id, 0::bigint AS n"
    " UNION ALL SELECT s.id, w.n FROM walk JOIN wanted w ON w.n = walk.n + 1"
    " JOIN scopes s ON s.project_id = %s AND s.parent_id = walk.id AND s.kind = w.kind AND s.name = w.name"
    ") SELECT id FROM walk ORDER BY n"
)


def _walk(conn: Connection, project: Project, segments: list[tuple[ScopeKind, str]]) -> list[UUID]:
    rows = conn.execute(
        _WALK,
        ([kind.value for kind, _ in segments], [name for _, name in segments], project.root_scope_id, project.id),
    ).fetchall()
    return [row["id"] for row in rows]


def existing_visible(conn: Connection, project: Project, ref: ScopeRef) -> tuple[list[UUID], bool]:
    segments = ref.segments()
    path = _walk(conn, project, segments)
    return path[::-1], len(path) == len(segments) + 1


def known_visible(conn: Connection, project: Project, ref: ScopeRef) -> list[UUID] | None:
    visible, complete = existing_visible(conn, project, ref)
    return visible if complete else None


def resolve_visible(conn: Connection, project: Project, ref: ScopeRef, *, create: bool) -> list[UUID]:
    segments = ref.segments()
    path = _walk(conn, project, segments)
    for kind, name in segments[len(path) - 1 :]:
        if not create:
            raise NotFoundError(f"scope {kind.value}={name!r} does not exist yet")
        lookup = (project.id, path[-1], kind.value, name)
        row = conn.execute(
            "INSERT INTO scopes (project_id, parent_id, kind, name) VALUES (%s, %s, %s, %s) "
            "ON CONFLICT DO NOTHING RETURNING id",
            lookup,
        ).fetchone()
        if row is None:
            row = fetch_one(
                conn,
                "SELECT id FROM scopes WHERE project_id = %s AND parent_id = %s AND kind = %s AND name = %s",
                lookup,
            )
        path.append(row["id"])
    return path[::-1]


def resolve_scope(conn: Connection, project: Project, ref: ScopeRef, *, create: bool) -> UUID:
    return resolve_visible(conn, project, ref, create=create)[0]


def ancestor_of_kind(conn: Connection, scope_id: UUID, kind: ScopeKind) -> UUID:
    row = conn.execute(
        "WITH RECURSIVE up AS ("
        " SELECT id, parent_id, kind, 0 AS depth FROM scopes WHERE id = %s"
        " UNION ALL SELECT s.id, s.parent_id, s.kind, up.depth + 1 FROM scopes s JOIN up ON s.id = up.parent_id"
        ") SELECT id FROM up WHERE kind = %s AND depth > 0",
        (scope_id, kind.value),
    ).fetchone()
    if row is None:
        raise ValidationFailedError(f"the fact's scope has no {kind.value} scope above it to publish to")
    ancestor: UUID = row["id"]
    return ancestor


def visible_scope_ids(conn: Connection, scope_id: UUID) -> list[UUID]:
    rows = conn.execute(
        "WITH RECURSIVE up AS ("
        " SELECT id, parent_id FROM scopes WHERE id = %s"
        " UNION ALL SELECT s.id, s.parent_id FROM scopes s JOIN up ON s.id = up.parent_id"
        ") SELECT id FROM up",
        (scope_id,),
    ).fetchall()
    return [row["id"] for row in rows]


def subtree_scope_ids(conn: Connection, scope_id: UUID) -> list[UUID]:
    rows = conn.execute(
        "WITH RECURSIVE down AS ("
        " SELECT id FROM scopes WHERE id = %s"
        " UNION ALL SELECT s.id FROM scopes s JOIN down ON s.parent_id = down.id"
        ") SELECT id FROM down",
        (scope_id,),
    ).fetchall()
    return [row["id"] for row in rows]


def list_scopes(conn: Connection, project: Project) -> list[ScopeView]:
    rows = conn.execute(
        "WITH RECURSIVE tree AS ("
        " SELECT id, kind, name, parent_id, ARRAY[]::text[] AS path FROM scopes"
        " WHERE project_id = %s AND parent_id IS NULL"
        " UNION ALL SELECT s.id, s.kind, s.name, s.parent_id, tree.path || (s.kind::text || '=' || s.name)"
        " FROM scopes s JOIN tree ON s.parent_id = tree.id"
        ") SELECT * FROM tree ORDER BY array_length(path, 1) NULLS FIRST, path",
        (project.id,),
    ).fetchall()
    return [
        ScopeView(
            id=row["id"],
            kind=ScopeKind(row["kind"]),
            name=row["name"],
            parent_id=row["parent_id"],
            path=row["path"],
        )
        for row in rows
    ]
