from __future__ import annotations

import argparse
import json
import os
import platform
import random
import statistics
import sys
import time
import uuid
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import psycopg
from agentmem_server.config import EmbeddingSettings, RetrievalSettings, Settings
from agentmem_server.db.migrate import migrate
from agentmem_server.db.pool import Database, connect
from agentmem_server.domain.inputs import FactInput, ObjectInput
from agentmem_server.domain.models import ScopeRef, TimeFilter
from agentmem_server.domain.reads import ContextRequest, SearchRequest
from agentmem_server.embeddings.factory import build_embedder
from agentmem_server.retrieval.search import iterative_nearest_sql, nearest_sql
from agentmem_server.retrieval.tokens import build_counter
from agentmem_server.services.indexing import build_vector_index
from agentmem_server.services.reads import ReadService
from agentmem_server.services.runtime import Runtime
from agentmem_server.services.writes import WriteService
from agentmem_server.store import facts as fact_store
from agentmem_server.store.log import WriteContext
from agentmem_server.store.scopes import Project, ensure_project, resolve_scope, visible_scope_ids
from agentmem_server.store.vector_index import FACT_VECTORS, index_name

FIRST = ["Asha", "Ben", "Chen", "Dara", "Eli", "Farah", "Gopal", "Hana", "Ivan", "Jia", "Kofi", "Lena"]
LAST = ["Rao", "Smith", "Okafor", "Silva", "Kim", "Novak", "Haddad", "Mehta", "Ito", "Byrne"]
CITIES = ["Hyderabad", "Pune", "Lisbon", "Nairobi", "Osaka", "Denver", "Leeds", "Recife", "Hanoi", "Gdansk"]
COMPANIES = ["Northwind", "Contoso", "Globex", "Initech", "Umbrella", "Hooli", "Vandelay", "Stark Labs"]
TOPICS = ["chess", "cycling", "pottery", "jazz", "sailing", "baking", "astronomy", "climbing", "poetry", "go"]
SLOTS = [
    ("lives_in", "one", CITIES),
    ("works_at", "one", COMPANIES),
    ("enjoys", "many", TOPICS),
    ("visited", "many", CITIES),
]


@dataclass(frozen=True)
class Timing:
    name: str
    samples: list[float]

    def summary(self) -> dict[str, float]:
        ordered = sorted(self.samples)

        def pick(share: float) -> float:
            return ordered[min(len(ordered) - 1, round(share * (len(ordered) - 1)))] * 1000

        return {
            "count": len(ordered),
            "p50_ms": round(pick(0.50), 2),
            "p95_ms": round(pick(0.95), 2),
            "p99_ms": round(pick(0.99), 2),
            "mean_ms": round(statistics.fmean(ordered) * 1000, 2),
        }


def timed(action: Callable[[], object]) -> float:
    start = time.perf_counter()
    action()
    return time.perf_counter() - start


def person(index: int) -> str:
    return f"{FIRST[index % len(FIRST)]} {LAST[(index // len(FIRST)) % len(LAST)]} {index}"


def fact_for(rng: random.Random, people: int) -> FactInput:
    predicate, cardinality, values = SLOTS[rng.randrange(len(SLOTS))]
    return FactInput.model_validate(
        {
            "subject": person(rng.randrange(people)),
            "predicate": predicate,
            "cardinality": cardinality,
            "object": ObjectInput(entity=values[rng.randrange(len(values))]),
        }
    )


def create_database(admin_url: str) -> str:
    name = "agentmem_bench_" + uuid.uuid4().hex[:10]
    with psycopg.connect(admin_url, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    base, _, _ = admin_url.rpartition("/")
    url = f"{base}/{name}"
    conn = connect(url, vectors=False)
    migrate(conn)
    conn.close()
    return url


def drop_database(admin_url: str, url: str) -> None:
    name = url.rpartition("/")[2]
    with psycopg.connect(admin_url, autocommit=True) as admin:
        admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


def seed(runtime: Runtime, project: Project, facts: int, people: int, workers: int, seed_value: int) -> Timing:
    writes = WriteService(runtime)
    scopes = [ScopeRef(user=f"user-{index}") for index in range(workers)]

    def run(worker: int) -> list[float]:
        rng = random.Random(seed_value + worker)
        share = facts // workers + (1 if worker < facts % workers else 0)
        return [
            timed(lambda: writes.remember(project, scopes[worker], fact_for(rng, people), WriteContext()))
            for _ in range(share)
        ]

    with ThreadPoolExecutor(max_workers=workers) as pool:
        samples = [value for batch in pool.map(run, range(workers)) for value in batch]
    return Timing("remember", samples)


def plan_uses_index(runtime: Runtime, project: Project, scope: ScopeRef, query: str) -> bool:
    shape = runtime.vector_indexes.shape_for(runtime.embedder.model_id)
    if shape is None:
        return False
    vector = runtime.embedder.embed([query])[0]
    where, params = fact_store.time_clause(TimeFilter())
    settings = runtime.settings.retrieval
    with runtime.db.snapshot(project.id) as conn:
        visible = list(visible_scope_ids(conn, resolve_scope(conn, project, scope, create=False)))
        if runtime.vector_indexes.iterative_scan:
            conn.execute("SELECT set_config('hnsw.iterative_scan', %s, true)", (settings.hnsw_iterative_scan,))
            statement = iterative_nearest_sql(runtime.embedder.model_id, shape, where)
            args = [list(vector), visible, *params, list(vector), 50]
        else:
            statement = nearest_sql(runtime.embedder.model_id, shape, where)
            args = [list(vector), list(vector), 200, visible, *params, 50]
        plan = conn.execute(b"EXPLAIN " + statement.as_bytes(conn), args).fetchall()
    name = index_name(FACT_VECTORS, runtime.embedder.model_id, shape.precision)
    return any(f"Index Scan using {name}" in str(next(iter(row.values()))) for row in plan)


def _precision_of(runtime: Runtime) -> str | None:
    shape = runtime.vector_indexes.shape_for(runtime.embedder.model_id)
    return shape.precision.value if shape is not None else None


def queries(rng: random.Random, people: int, count: int) -> list[str]:
    templates: list[Callable[[], str]] = [
        lambda: f"where does {person(rng.randrange(people))} live",
        lambda: f"who works at {COMPANIES[rng.randrange(len(COMPANIES))]}",
        lambda: f"people who enjoy {TOPICS[rng.randrange(len(TOPICS))]}",
        lambda: f"{person(rng.randrange(people))} employer and hobbies",
    ]
    return [templates[rng.randrange(len(templates))]() for _ in range(count)]


def measure_reads(reads: ReadService, project: Project, scope: ScopeRef, texts: list[str]) -> tuple[Timing, Timing]:
    def search_once(text: str) -> float:
        return timed(lambda: reads.search(project, scope, SearchRequest(query=text, k=10), WriteContext()))

    def context_once(text: str) -> float:
        return timed(
            lambda: reads.context(project, scope, ContextRequest(query=text, token_budget=2000, k=20), WriteContext())
        )

    search = Timing("search", [search_once(text) for text in texts])
    context = Timing("context", [context_once(text) for text in texts])
    return search, context


def environment(url: str) -> dict[str, object]:
    with psycopg.connect(url) as conn:
        version = conn.execute("SHOW server_version").fetchone()
        vector = conn.execute("SELECT extversion FROM pg_extension WHERE extname = 'vector'").fetchone()
    memory = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1024**3
    return {
        "cpu_count": os.cpu_count(),
        "memory_gib": round(memory, 1),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "postgres": version[0] if version else None,
        "pgvector": vector[0] if vector else None,
        "postgres_on_same_host": True,
    }


def run(args: argparse.Namespace) -> dict[str, object]:
    url = args.reuse or create_database(args.admin_url)
    settings = Settings.model_validate(
        {
            "database_url": url,
            "pool_max_size": args.workers + 4,
            "embedding": EmbeddingSettings(provider=args.embedder),
            "reader_pool_max_size": args.reader_pool,
            "retrieval": RetrievalSettings(
                token_counter="utf8-bytes",
                vector_index=args.vector_index,
                vector_index_min_rows=0,
                fuzzy_statements=args.fuzzy_statements,
                link_seed_facts=args.link_seed_facts,
            ),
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
            project = ensure_project(conn, "bench")
        if args.vector_index != "none":
            build_vector_index(runtime)
        people = max(1, args.facts // 8)
        writes: Timing | None = None
        seed_seconds: float | None = None
        if args.reuse is None:
            started = time.perf_counter()
            writes = seed(runtime, project, args.facts, people, args.workers, args.seed)
            seed_seconds = time.perf_counter() - started
        elif args.extra_writes > 0:
            writes = seed(runtime, project, args.extra_writes, people, args.workers, args.seed + 1)
        with connect(url, vectors=False) as owner:
            owner.autocommit = True
            owner.execute("VACUUM ANALYZE")
        rng = random.Random(args.seed)
        scope = ScopeRef(user="user-0")
        texts = queries(rng, people, args.queries)
        reads = ReadService(runtime)
        exact = ReadService(
            Runtime(
                db=db,
                settings=settings.model_copy(
                    update={"retrieval": settings.retrieval.model_copy(update={"vector_index": "none"})}
                ),
                embedder=runtime.embedder,
                extractor=None,
                counter=runtime.counter,
            )
        )
        search, context = measure_reads(reads, project, scope, texts)
        search_exact, context_exact = measure_reads(exact, project, scope, texts)
        with db.connection(system=True) as conn:
            stored = conn.execute("SELECT count(*) AS n FROM facts").fetchone()
            visible = conn.execute(
                "SELECT count(*) AS n FROM facts f JOIN scopes s ON s.id = f.scope_id WHERE s.name = 'user-0'"
            ).fetchone()
            conn.rollback()
        return {
            "recorded_at": datetime.now(UTC).isoformat(),
            "facts_written": args.facts,
            "fact_rows": stored["n"] if stored else None,
            "rows_in_searched_scope": visible["n"] if visible else None,
            "writers": args.workers,
            "embedder": runtime.embedder.model_id,
            "vector_index": args.vector_index,
            "reader_pool": args.reader_pool,
            "fuzzy_statements": args.fuzzy_statements,
            "link_seed_facts": args.link_seed_facts,
            "vector_query_uses_index": plan_uses_index(runtime, project, scope, texts[0]),
            "iterative_index_scan": runtime.vector_indexes.iterative_scan,
            "index_precision": _precision_of(runtime),
            "reused_database": args.reuse is not None,
            "extra_writes": args.extra_writes if args.reuse is not None else 0,
            "seed_seconds": round(seed_seconds, 1) if seed_seconds is not None else None,
            "write_throughput_per_s": round(args.facts / seed_seconds, 1) if seed_seconds is not None else None,
            "remember": writes.summary() if writes is not None else None,
            "search": search.summary(),
            "context": context.summary(),
            "search_exact_vectors": search_exact.summary(),
            "context_exact_vectors": context_exact.summary(),
            "environment": environment(url),
        }
    finally:
        db.close()
        if not args.keep and args.reuse is None:
            drop_database(args.admin_url, url)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="measure agentmem write and read latency on synthetic data")
    parser.add_argument("--facts", type=int, default=10_000)
    parser.add_argument("--queries", type=int, default=200)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--embedder", default="hashing", choices=["hashing", "fastembed", "openai_compatible"])
    parser.add_argument("--vector-index", default="hnsw", choices=["hnsw", "none"])
    parser.add_argument(
        "--admin-url",
        default=os.environ.get("AGENTMEM_TEST_ADMIN_URL", "postgresql://agentmem:agentmem@localhost:5432/postgres"),
    )
    parser.add_argument("--reader-pool", type=int, default=8, help="0 runs search channels one after another")
    parser.add_argument("--fuzzy-statements", action="store_true", help="also run whole-statement fuzzy matching")
    parser.add_argument(
        "--link-seed-facts", type=int, default=5, help="top results whose object entity is followed; 0 turns it off"
    )
    parser.add_argument("--keep", action="store_true")
    parser.add_argument(
        "--reuse", help="database URL kept by an earlier --keep run; skips seeding and only measures reads"
    )
    parser.add_argument("--extra-writes", type=int, default=0, help="with --reuse, time this many more writes")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    result = run(args)
    text = json.dumps(result, indent=2)
    print(text)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
