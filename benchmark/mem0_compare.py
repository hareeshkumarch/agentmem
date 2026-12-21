from __future__ import annotations

import argparse
import importlib.metadata
import json
import os
import random
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
from agentmem_server.domain.inputs import FactInput
from agentmem_server.embeddings.hashing import HashingEmbedder

from benchmark.latency import Timing, environment, fact_for, queries


def statement(fact: FactInput) -> str:
    words = [*([fact.subject] if fact.subject is not None else []), *fact.predicate.split("_")]
    if fact.object is not None:
        words.append(fact.object.entity if fact.object.entity is not None else str(fact.object.value))
    return " ".join(words)


def workload(facts: int, workers: int, seed_value: int) -> dict[str, list[str]]:
    people = max(1, facts // 8)
    by_user: dict[str, list[str]] = {}
    for worker in range(workers):
        rng = random.Random(seed_value + worker)
        share = facts // workers + (1 if worker < facts % workers else 0)
        by_user[f"user-{worker}"] = [statement(fact_for(rng, people)) for _ in range(share)]
    return by_user


def create_vector_database(admin_url: str) -> str:
    name = "mem0_bench_" + os.urandom(5).hex()
    with psycopg.connect(admin_url, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    url = f"{admin_url.rpartition('/')[0]}/{name}"
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
    return url


def build_memory(url: str, dimensions: int, history_dir: Path) -> Any:
    from mem0 import Memory
    from mem0.embeddings.base import EmbeddingBase

    hashing = HashingEmbedder(dimensions, (3, 4, 5))

    class SharedHashing(EmbeddingBase):  # type: ignore[misc]
        def __init__(self) -> None:
            pass

        def embed(self, text: str, memory_action: str | None = None) -> list[float]:
            return hashing.embed([text])[0]

    memory = Memory.from_config(
        {
            "vector_store": {
                "provider": "pgvector",
                "config": {
                    "connection_string": url,
                    "collection_name": "memories",
                    "embedding_model_dims": dimensions,
                    "hnsw": True,
                    "maxconn": 12,
                },
            },
            "embedder": {"provider": "openai", "config": {"api_key": "not-called", "embedding_dims": dimensions}},
            "llm": {"provider": "openai", "config": {"api_key": "not-called"}},
            "history_db_path": str(history_dir / "history.db"),
        }
    )
    memory.embedding_model = SharedHashing()
    return memory


def add_all(memory: Any, by_user: dict[str, list[str]]) -> tuple[Timing, float]:
    first_user = next(iter(by_user))
    first, *rest = by_user[first_user]
    timing = Timing("add", [])
    started = time.perf_counter()
    memory.add(first, user_id=first_user, infer=False)
    timing.samples.append(time.perf_counter() - started)
    remaining = {**by_user, first_user: rest}

    def run(user: str) -> list[float]:
        samples: list[float] = []
        for text in remaining[user]:
            began = time.perf_counter()
            memory.add(text, user_id=user, infer=False)
            samples.append(time.perf_counter() - began)
        return samples

    with ThreadPoolExecutor(max_workers=len(remaining)) as pool:
        for samples in pool.map(run, list(remaining)):
            timing.samples.extend(samples)
    return timing, time.perf_counter() - started


def search_all(memory: Any, texts: list[str], warmup: int) -> Timing:
    for text in texts[:warmup]:
        memory.search(text, top_k=10, filters={"user_id": "user-0"})
    timing = Timing("search", [])
    for text in texts:
        began = time.perf_counter()
        memory.search(text, top_k=10, filters={"user_id": "user-0"})
        timing.samples.append(time.perf_counter() - began)
    return timing


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--admin-url", default="postgresql://agentmem:agentmem@localhost:5432/postgres")
    parser.add_argument("--facts", type=int, default=10_000)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--queries", type=int, default=200)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--dimensions", type=int, default=512)
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    os.environ["MEM0_TELEMETRY"] = "false"
    by_user = workload(args.facts, args.workers, args.seed)
    texts = queries(random.Random(args.seed), max(1, args.facts // 8), args.queries)
    url = create_vector_database(args.admin_url)
    try:
        with tempfile.TemporaryDirectory() as history:
            memory = build_memory(url, args.dimensions, Path(history))
            adds, seconds = add_all(memory, by_user)
            with psycopg.connect(url, autocommit=True) as conn:
                conn.execute("VACUUM ANALYZE")
            searches = search_all(memory, texts, warmup=20)
        result = {
            "recorded_at": datetime.now(UTC).isoformat(),
            "system": "mem0 open source",
            "version": importlib.metadata.version("mem0ai"),
            "facts": args.facts,
            "writers": args.workers,
            "infer": False,
            "embedder": f"agentmem hashing embedder, {args.dimensions} dimensions, shared with the agentmem run",
            "vector_store": "pgvector with an HNSW index, same Postgres server",
            "searched_user": "user-0",
            "write_throughput_per_s": round(args.facts / seconds, 1),
            "add": adds.summary(),
            "search": searches.summary(),
            "environment": environment(url),
        }
        print(json.dumps(result, indent=2))
        if args.out is not None:
            args.out.write_text(json.dumps(result, indent=2) + "\n")
    finally:
        if not args.keep:
            with psycopg.connect(args.admin_url, autocommit=True) as admin:
                admin.execute(f'DROP DATABASE "{url.rpartition("/")[2]}" WITH (FORCE)')


if __name__ == "__main__":
    main()
