from __future__ import annotations

import argparse
import json
import random
import statistics
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from uuid import UUID

from agentmem_server.config import RetrievalSettings, Settings
from agentmem_server.db.pool import Connection, Database
from agentmem_server.domain.models import ScopeRef
from agentmem_server.domain.values import normalize_text
from agentmem_server.store.entities import entities_named_in
from agentmem_server.store.scopes import ensure_project, resolve_scope, visible_scope_ids

from benchmark.latency import queries

FULL_SCAN = (
    "SELECT DISTINCT a.entity_id FROM entity_aliases a JOIN entities e ON e.id = a.entity_id "
    "WHERE a.scope_id = ANY(%s) AND e.merged_into IS NULL AND word_similarity(a.alias_norm, %s) >= %s"
)


def full_scan(conn: Connection, visible: Sequence[UUID], text: str, threshold: float) -> set[UUID]:
    rows = conn.execute(FULL_SCAN, (list(visible), normalize_text(text), threshold)).fetchall()
    return {row["entity_id"] for row in rows}


def timings(texts: Sequence[str], lookup: Callable[[str], set[UUID]]) -> dict[str, float]:
    spent: list[float] = []
    for text in texts:
        started = time.perf_counter()
        lookup(text)
        spent.append((time.perf_counter() - started) * 1000)
    spent.sort()
    return {
        "p50_ms": round(statistics.median(spent), 2),
        "p95_ms": round(spent[int(len(spent) * 0.95)], 2),
        "max_ms": round(spent[-1], 2),
    }


def run(args: argparse.Namespace) -> dict[str, object]:
    settings = Settings.model_validate({"database_url": args.database_url, "reader_pool_max_size": 0})
    threshold = RetrievalSettings().entity_match_threshold
    db = Database(settings)
    db.open()
    try:
        with db.transaction() as conn:
            project = ensure_project(conn, args.project)
        with db.transaction(project.id) as conn:
            scope = resolve_scope(conn, project, ScopeRef(user=args.user), create=False)
            visible = visible_scope_ids(conn, scope)
            aliases = conn.execute("SELECT count(*) AS n FROM entity_aliases").fetchone()
        texts = queries(random.Random(args.seed), args.people, args.queries)
        with db.snapshot(project.id) as conn:
            indexed: dict[str, set[UUID]] = {}
            scanned: dict[str, set[UUID]] = {}

            def index_lookup(text: str) -> set[UUID]:
                indexed[text] = set(entities_named_in(conn, visible, text, threshold, numbers_must_match=False))
                return indexed[text]

            def scan_lookup(text: str) -> set[UUID]:
                scanned[text] = full_scan(conn, visible, text, threshold)
                return scanned[text]

            scan_timing = timings(texts, scan_lookup)
            index_timing = timings(texts, index_lookup)
        return {
            "aliases": aliases["n"] if aliases else 0,
            "queries": len(texts),
            "threshold": threshold,
            "full_scan": scan_timing,
            "trigram_postings": index_timing,
            "different_answers": sum(1 for text in texts if indexed[text] != scanned[text]),
            "queries_naming_an_entity": sum(1 for text in texts if indexed[text]),
        }
    finally:
        db.close()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="time entity-name lookup against a full word-similarity scan")
    parser.add_argument("database_url", help="a database kept by latency.py --keep")
    parser.add_argument("--project", default="bench")
    parser.add_argument("--user", default="user-0")
    parser.add_argument("--people", type=int, default=12_500)
    parser.add_argument("--queries", type=int, default=200)
    parser.add_argument("--seed", type=int, default=11)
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
