from __future__ import annotations

import argparse
import json
import random
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from agentmem_server.config import EmbeddingSettings, RetrievalSettings, Settings
from agentmem_server.db.pool import Connection, Database
from agentmem_server.domain.models import ScopeRef, TimeFilter
from agentmem_server.domain.reads import ContextRequest, SearchRequest
from agentmem_server.embeddings.factory import build_embedder
from agentmem_server.retrieval.tokens import build_counter
from agentmem_server.services.reads import ReadService
from agentmem_server.services.runtime import Runtime
from agentmem_server.store.facts import time_clause
from agentmem_server.store.log import WriteContext
from agentmem_server.store.scopes import ensure_project, resolve_scope, visible_scope_ids

from benchmark.latency import COMPANIES, TOPICS, person


@dataclass(frozen=True)
class Question:
    text: str
    predicates: tuple[str, ...]
    subject: str | None = None
    obj: str | None = None


def questions(rng: random.Random, people: int, count: int) -> list[Question]:
    makers: list[Callable[[], Question]] = [
        lambda: _about("where does {} live", rng, people, ("lives_in",)),
        lambda: _object("who works at {}", COMPANIES[rng.randrange(len(COMPANIES))], ("works_at",)),
        lambda: _object("people who enjoy {}", TOPICS[rng.randrange(len(TOPICS))], ("enjoys",)),
        lambda: _about("{} employer and hobbies", rng, people, ("works_at", "enjoys")),
    ]
    return [makers[rng.randrange(len(makers))]() for _ in range(count)]


def _about(template: str, rng: random.Random, people: int, predicates: tuple[str, ...]) -> Question:
    name = person(rng.randrange(people))
    return Question(text=template.format(name), predicates=predicates, subject=name)


def _object(template: str, name: str, predicates: tuple[str, ...]) -> Question:
    return Question(text=template.format(name), predicates=predicates, obj=name)


def relevant(conn: Connection, visible: Sequence[UUID], question: Question) -> set[UUID]:
    where, params = time_clause(TimeFilter())
    if question.subject is not None:
        join, name = "JOIN entities n ON n.id = f.subject_id", question.subject
    else:
        join, name = "JOIN entities n ON n.id = f.object_entity_id", question.obj or ""
    rows = conn.execute(
        f"SELECT f.id FROM facts f {join} WHERE f.scope_id = ANY(%s) AND f.predicate = ANY(%s) "
        f"AND lower(n.name) = lower(%s) AND f.status = 'asserted' AND {where}",
        [list(visible), list(question.predicates), name, *params],
    ).fetchall()
    return {row["id"] for row in rows}


def score(ranked: Sequence[UUID], wanted: set[UUID], k: int) -> dict[str, float]:
    top = list(ranked[:k])
    hits = [fact_id in wanted for fact_id in top]
    first = next((index for index, hit in enumerate(hits) if hit), None)
    possible = min(k, len(wanted))
    return {
        "precision": sum(hits) / k,
        "recall": sum(hits) / possible if possible else 1.0,
        "reciprocal_rank": 1.0 / (first + 1) if first is not None else 0.0,
        "top1": 1.0 if hits and hits[0] else 0.0,
    }


def mean(rows: Sequence[dict[str, float]]) -> dict[str, float]:
    keys = list(dict.fromkeys(key for row in rows for key in row))
    return {
        key: round(sum(row[key] for row in rows if key in row) / sum(1 for row in rows if key in row), 4)
        for key in keys
    }


def about_subject(subjects: Sequence[str], question: Question, k: int) -> dict[str, float]:
    if question.subject is None or not subjects:
        return {}
    top = subjects[:k]
    return {"on_subject": sum(1 for name in top if name.casefold() == question.subject.casefold()) / len(top)}


def run(args: argparse.Namespace) -> dict[str, object]:
    settings = Settings.model_validate(
        {
            "database_url": args.database_url,
            "embedding": EmbeddingSettings(provider=args.embedder),
            "retrieval": RetrievalSettings(token_counter="utf8-bytes", vector_index_min_rows=0),
        }
    )
    db = Database(settings)
    db.open()
    runtime = Runtime(
        db=db,
        settings=settings,
        embedder=build_embedder(settings.embedding),
        extractor=None,
        counter=build_counter(settings.retrieval.token_counter),
    )
    try:
        with db.transaction() as conn:
            project = ensure_project(conn, args.project)
        scope = ScopeRef(user=args.user)
        with db.transaction(project.id) as conn:
            visible = visible_scope_ids(conn, resolve_scope(conn, project, scope, create=False))
        asked = questions(random.Random(args.seed), args.people, args.queries)
        reads = ReadService(runtime)
        searched: list[dict[str, float]] = []
        packed: list[dict[str, float]] = []
        answerable = 0
        for question in asked:
            with db.snapshot(project.id) as conn:
                wanted = relevant(conn, visible, question)
            if not wanted:
                continue
            answerable += 1
            hits = reads.search(project, scope, SearchRequest(query=question.text, k=args.k), WriteContext())
            searched.append(
                score([hit.fact.id for hit in hits.hits], wanted, args.k)
                | about_subject([hit.fact.subject.name for hit in hits.hits], question, args.k)
            )
            context = reads.context(
                project, scope, ContextRequest(query=question.text, token_budget=2000, k=20), WriteContext()
            )
            packed.append(
                score([fact.id for fact in context.facts], wanted, args.k)
                | about_subject([fact.subject.name for fact in context.facts], question, args.k)
            )
        return {
            "queries": len(asked),
            "answerable": answerable,
            "k": args.k,
            "search": mean(searched),
            "context": mean(packed),
        }
    finally:
        db.close()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="score search and context against the facts that answer each query")
    parser.add_argument("database_url", help="a database kept by latency.py --keep")
    parser.add_argument("--project", default="bench")
    parser.add_argument("--user", default="user-0")
    parser.add_argument("--people", type=int, default=12_500)
    parser.add_argument("--queries", type=int, default=200)
    parser.add_argument("--seed", type=int, default=11)
    parser.add_argument("--k", type=int, default=10)
    parser.add_argument("--embedder", default="hashing", choices=["hashing", "fastembed", "openai_compatible"])
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    result = run(args)
    text = json.dumps(result, indent=2)
    if args.out is not None:
        args.out.write_text(text + "\n")
    sys.stdout.write(text + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
