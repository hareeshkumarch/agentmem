from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from psycopg import sql

from agentmem_server.db.pool import Connection
from agentmem_server.services.runtime import Runtime, predicate_text
from agentmem_server.store.scopes import Project


@dataclass(frozen=True)
class Pending:
    key: str
    text: str


@dataclass(frozen=True)
class Target:
    label: str
    table: str
    pending_sql: str
    insert_sql: str
    start: str


FACTS = Target(
    label="facts",
    table="fact_embeddings",
    pending_sql=(
        "SELECT f.id AS k0, f.statement AS text FROM facts f WHERE f.id > %(after)s::uuid "
        "AND NOT EXISTS (SELECT 1 FROM fact_embeddings fe WHERE fe.fact_id = f.id AND fe.model = %(model)s) "
        "ORDER BY f.id LIMIT %(limit)s"
    ),
    insert_sql=(
        "INSERT INTO fact_embeddings (fact_id, model, embedding) "
        "SELECT f.id, %(model)s, v.embedding::vector FROM unnest(%(k0)s::uuid[], %(vectors)s::text[]) "
        "AS v (id, embedding) JOIN facts f ON f.id = v.id ON CONFLICT (fact_id, model) DO NOTHING"
    ),
    start=str(UUID(int=0)),
)
ENTITIES = Target(
    label="entities",
    table="entity_embeddings",
    pending_sql=(
        "SELECT e.id AS k0, e.name AS text FROM entities e WHERE e.id > %(after)s::uuid "
        "AND NOT EXISTS (SELECT 1 FROM entity_embeddings ee WHERE ee.entity_id = e.id AND ee.model = %(model)s) "
        "ORDER BY e.id LIMIT %(limit)s"
    ),
    insert_sql=(
        "INSERT INTO entity_embeddings (entity_id, model, embedding) "
        "SELECT e.id, %(model)s, v.embedding::vector FROM unnest(%(k0)s::uuid[], %(vectors)s::text[]) "
        "AS v (id, embedding) JOIN entities e ON e.id = v.id ON CONFLICT (entity_id, model) DO NOTHING"
    ),
    start=str(UUID(int=0)),
)
PREDICATES = Target(
    label="predicates",
    table="predicate_embeddings",
    pending_sql=(
        "SELECT p.name AS k0, p.description AS text FROM predicates p WHERE p.name > %(after)s "
        "AND NOT EXISTS (SELECT 1 FROM predicate_embeddings pe "
        "WHERE pe.project_id = p.project_id AND pe.name = p.name AND pe.model = %(model)s) "
        "ORDER BY p.name LIMIT %(limit)s"
    ),
    insert_sql=(
        "INSERT INTO predicate_embeddings (project_id, name, model, embedding) "
        "SELECT p.project_id, p.name, %(model)s, v.embedding::vector "
        "FROM unnest(%(k0)s::text[], %(vectors)s::text[]) AS v (name, embedding) "
        "JOIN predicates p ON p.name = v.name ON CONFLICT (project_id, name, model) DO NOTHING"
    ),
    start="",
)
TARGETS = (FACTS, ENTITIES, PREDICATES)


@dataclass
class ProjectReport:
    project: str
    added: dict[str, int] = field(default_factory=dict)
    dropped: dict[str, int] = field(default_factory=dict)


def vector_text(vector: Sequence[float]) -> str:
    return "[" + ",".join(format(float(value), ".9g") for value in vector) + "]"


def _text_for(target: Target, row: dict[str, Any]) -> str:
    if target is PREDICATES:
        return predicate_text(str(row["k0"]), row["text"] or "")
    return str(row["text"])


class ReembedService:
    def __init__(self, runtime: Runtime, batch: int) -> None:
        if batch < 1:
            raise ValueError("the batch size must be at least 1")
        self._rt = runtime
        self._batch = batch

    def projects(self, name: str | None) -> list[Project]:
        with self._rt.db.read(system=True) as conn:
            rows = conn.execute(
                "SELECT p.id, p.name, s.id AS root_scope_id FROM projects p "
                "JOIN scopes s ON s.project_id = p.id AND s.kind = 'project' "
                "WHERE %(name)s::text IS NULL OR p.name = %(name)s ORDER BY p.name",
                {"name": name},
            ).fetchall()
        return [Project(id=row["id"], name=row["name"], root_scope_id=row["root_scope_id"]) for row in rows]

    def coverage(self, project: Project) -> dict[str, tuple[int, int]]:
        model = self._rt.embedder.model_id
        with self._rt.db.read(project.id) as conn:
            return {target.label: _coverage(conn, target, model) for target in TARGETS}

    def run(
        self, project: Project, *, drop_old: bool, progress: Callable[[str, int], None] | None = None
    ) -> ProjectReport:
        report = ProjectReport(project=project.name)
        model = self._rt.embedder.model_id
        for target in TARGETS:
            added = 0
            after = target.start
            while True:
                with self._rt.db.read(project.id) as conn:
                    rows = conn.execute(
                        target.pending_sql, {"after": after, "model": model, "limit": self._batch}
                    ).fetchall()
                if not rows:
                    break
                pending = [Pending(key=str(row["k0"]), text=_text_for(target, row)) for row in rows]
                added += self._store(project, target, pending)
                after = str(rows[-1]["k0"])
                if progress is not None:
                    progress(target.label, added)
            report.added[target.label] = added
            if drop_old:
                with self._rt.db.transaction(project.id) as conn:
                    report.dropped[target.label] = conn.execute(
                        sql.SQL("DELETE FROM {} WHERE model <> %s").format(sql.Identifier(target.table)), (model,)
                    ).rowcount
        return report

    def _store(self, project: Project, target: Target, pending: Sequence[Pending]) -> int:
        vectors = self._rt.embed_many(item.text for item in pending)
        keyed = [(item.key, vectors[item.text]) for item in pending if item.text in vectors]
        if not keyed:
            return 0
        with self._rt.db.transaction(project.id) as conn:
            return conn.execute(
                target.insert_sql,
                {
                    "model": self._rt.embedder.model_id,
                    "k0": [key for key, _ in keyed],
                    "vectors": [vector_text(vector) for _, vector in keyed],
                },
            ).rowcount


def _coverage(conn: Connection, target: Target, model: str) -> tuple[int, int]:
    total = conn.execute(
        sql.SQL("SELECT count(*) AS n FROM {}").format(sql.Identifier(target.label)),
    ).fetchone()
    covered = conn.execute(
        sql.SQL("SELECT count(*) AS n FROM {} WHERE model = %s").format(sql.Identifier(target.table)), (model,)
    ).fetchone()
    return (int(covered["n"]) if covered else 0, int(total["n"]) if total else 0)
