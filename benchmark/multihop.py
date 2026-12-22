from __future__ import annotations

import argparse
import json
import random
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from agentmem_server.config import EmbeddingSettings, RetrievalSettings, Settings
from agentmem_server.db.pool import Database, connect
from agentmem_server.domain.inputs import FactInput, ObjectInput
from agentmem_server.domain.models import ScopeRef
from agentmem_server.domain.reads import SearchRequest
from agentmem_server.embeddings.factory import build_embedder
from agentmem_server.retrieval.tokens import build_counter
from agentmem_server.services.indexing import build_vector_index
from agentmem_server.services.reads import ReadService
from agentmem_server.services.runtime import Runtime
from agentmem_server.services.writes import WriteService
from agentmem_server.store.log import WriteContext
from agentmem_server.store.scopes import Project, ensure_project

from benchmark.latency import CITIES, COMPANIES, Timing, create_database, drop_database, environment, person

SCOPE = ScopeRef(user="team")


@dataclass(frozen=True)
class Question:
    text: str
    subject: str
    predicate: str
    answer: str


def seed(runtime: Runtime, project: Project, people: int, rng: random.Random) -> dict[str, dict[str, str]]:
    writes = WriteService(runtime)
    known: dict[str, dict[str, str]] = {}
    names = [person(index) for index in range(people)]
    managers = names[: max(1, people // 10)]
    directors = names[: max(1, people // 100)]
    for name in names:
        record = {
            "lives_in": CITIES[rng.randrange(len(CITIES))],
            "works_at": COMPANIES[rng.randrange(len(COMPANIES))],
        }
        if name not in managers:
            record["reports_to"] = managers[rng.randrange(len(managers))]
        elif name not in directors:
            record["reports_to"] = directors[rng.randrange(len(directors))]
        known[name] = record
        for predicate, value in record.items():
            writes.remember(
                project,
                SCOPE,
                FactInput(subject=name, predicate=predicate, cardinality="one", object=ObjectInput(entity=value)),
                WriteContext(),
            )
    return known


def questions(known: dict[str, dict[str, str]], rng: random.Random, count: int) -> list[Question]:
    reporting = [name for name, record in known.items() if "reports_to" in record]
    asked: list[Question] = []
    for _ in range(count):
        name = reporting[rng.randrange(len(reporting))]
        manager = known[name]["reports_to"]
        if rng.randrange(2) == 0:
            asked.append(
                Question(f"where does the manager of {name} live", manager, "lives_in", known[manager]["lives_in"])
            )
        else:
            asked.append(
                Question(
                    f"which company does the manager of {name} work at", manager, "works_at", known[manager]["works_at"]
                )
            )
    return asked


def two_hop_questions(known: dict[str, dict[str, str]], rng: random.Random, count: int) -> list[Question]:
    reporting = [name for name, record in known.items() if "reports_to" in known.get(record.get("reports_to", ""), {})]
    asked: list[Question] = []
    for _ in range(count):
        name = reporting[rng.randrange(len(reporting))]
        top = known[known[name]["reports_to"]]["reports_to"]
        asked.append(
            Question(f"where does the manager of the manager of {name} live", top, "lives_in", known[top]["lives_in"])
        )
    return asked


def direct_questions(known: dict[str, dict[str, str]], rng: random.Random, count: int) -> list[Question]:
    names = list(known)
    asked: list[Question] = []
    for _ in range(count):
        name = names[rng.randrange(len(names))]
        asked.append(Question(f"where does {name} live", name, "lives_in", known[name]["lives_in"]))
    return asked


def answer_rank(reads: ReadService, project: Project, question: Question, k: int) -> tuple[int | None, float]:
    started = time.perf_counter()
    response = reads.search(project, SCOPE, SearchRequest(query=question.text, k=k), WriteContext())
    elapsed = time.perf_counter() - started
    for rank, hit in enumerate(response.hits, start=1):
        fact = hit.fact
        if (
            fact.subject.name == question.subject
            and fact.predicate == question.predicate
            and fact.object.display == question.answer
        ):
            return rank, elapsed
    return None, elapsed


def evaluate(reads: ReadService, project: Project, asked: Sequence[Question], k: int) -> dict[str, object]:
    timing = Timing("search", [])
    found = 0
    first = 0
    ranks: list[int] = []
    for question in asked:
        rank, elapsed = answer_rank(reads, project, question, k)
        timing.samples.append(elapsed)
        if rank is not None:
            found += 1
            ranks.append(rank)
            first += rank == 1
    return {
        "questions": len(asked),
        "answer_in_top_k": found,
        "answer_in_top_k_share": round(found / len(asked), 4),
        "answer_first": first,
        "mean_rank_when_found": round(sum(ranks) / len(ranks), 2) if ranks else None,
        "search": timing.summary(),
    }


def reader(runtime: Runtime, link_seed_facts: int, link_damping: float, link_hops: int) -> ReadService:
    return ReadService(
        runtime.with_retrieval(link_seed_facts=link_seed_facts, link_damping=link_damping, link_hops=link_hops)
    )


def run(args: argparse.Namespace) -> dict[str, object]:
    url = create_database(args.admin_url)
    settings = Settings.model_validate(
        {
            "database_url": url,
            "embedding": EmbeddingSettings(provider="hashing"),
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
            project = ensure_project(conn, "multihop")
        build_vector_index(runtime)
        rng = random.Random(args.seed)
        known = seed(runtime, project, args.people, rng)
        with connect(url, vectors=False) as owner:
            owner.autocommit = True
            owner.execute("VACUUM ANALYZE")
        asked = questions(known, rng, args.questions)
        deeper = two_hop_questions(known, rng, args.questions)
        direct = direct_questions(known, rng, args.questions)
        plain = reader(runtime, 0, 1.0, 1)
        variants = {
            f"damping {damping}, hops {hops}": {
                name: evaluate(reader(runtime, args.link_seed_facts, damping, hops), project, batch, args.k)
                for name, batch in (("one_hop", asked), ("two_hop", deeper), ("direct", direct))
            }
            for damping in args.link_damping
            for hops in args.link_hops
        }
        return {
            "recorded_at": datetime.now(UTC).isoformat(),
            "people": args.people,
            "facts": sum(len(record) for record in known.values()),
            "k": args.k,
            "link_seed_facts": args.link_seed_facts,
            "embedder": runtime.embedder.model_id,
            "one_hop_question": "an attribute of the person someone reports to, asked by the first person's name",
            "two_hop_question": "where the manager of someone's manager lives, asked by the first person's name",
            "direct_question": "an attribute of the person named in the question",
            "without_links": {
                "one_hop": evaluate(plain, project, asked, args.k),
                "two_hop": evaluate(plain, project, deeper, args.k),
                "direct": evaluate(plain, project, direct, args.k),
            },
            "with_links": variants,
            "environment": environment(url),
        }
    finally:
        db.close()
        drop_database(args.admin_url, url)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="measure one- and two-hop questions with and without following entity links"
    )
    parser.add_argument("--admin-url", default="postgresql://agentmem:agentmem@localhost:5432/postgres")
    parser.add_argument("--people", type=int, default=1000)
    parser.add_argument("--questions", type=int, default=200)
    parser.add_argument("--k", type=int, default=10)
    parser.add_argument("--link-seed-facts", type=int, default=5)
    parser.add_argument("--link-damping", type=float, nargs="+", default=[0.7])
    parser.add_argument("--link-hops", type=int, nargs="+", default=[1, 2])
    parser.add_argument("--seed", type=int, default=5)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    result = run(args)
    print(json.dumps(result, indent=2))
    if args.out is not None:
        args.out.write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
