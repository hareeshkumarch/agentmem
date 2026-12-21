from __future__ import annotations

import argparse
import json
import os
import sys
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from agentmem_server.config import EmbeddingSettings, RetrievalSettings, Settings
from agentmem_server.db.pool import Database
from agentmem_server.domain.enums import FactStatus
from agentmem_server.domain.inputs import CorrectionInput, FactInput, RetractionInput
from agentmem_server.domain.models import FactFilter, ScopeRef, TimeFilter, WriteResult
from agentmem_server.domain.reads import SearchRequest
from agentmem_server.embeddings.factory import build_embedder
from agentmem_server.retrieval.tokens import build_counter
from agentmem_server.services.indexing import build_vector_index
from agentmem_server.services.reads import ReadService
from agentmem_server.services.runtime import Runtime
from agentmem_server.services.writes import WriteService
from agentmem_server.store.log import WriteContext
from agentmem_server.store.scopes import Project, ensure_project

from benchmark.latency import create_database, drop_database, environment


@dataclass(frozen=True)
class Written:
    subject: str
    predicate: str
    value: str
    at: datetime


@dataclass
class LatestWriteLog:
    entries: list[Written] = field(default_factory=list)
    cardinality: dict[tuple[str, str], str] = field(default_factory=dict)

    def answer(self, subject: str, predicate: str, known_at: datetime | None) -> list[str]:
        values = [
            entry.value
            for entry in self.entries
            if entry.subject == subject and entry.predicate == predicate and (known_at is None or entry.at <= known_at)
        ]
        if not values:
            return []
        if self.cardinality.get((subject, predicate)) == "one":
            return [values[-1]]
        return sorted(set(values))


@dataclass
class Tally:
    right: int = 0
    total: int = 0
    misses: list[dict[str, Any]] = field(default_factory=list)

    def add(self, correct: bool, detail: dict[str, Any]) -> None:
        self.total += 1
        if correct:
            self.right += 1
        elif len(self.misses) < 5:
            self.misses.append(detail)

    def summary(self) -> dict[str, Any]:
        return {
            "right": self.right,
            "total": self.total,
            "accuracy": round(self.right / self.total, 4) if self.total else None,
            "examples_missed": self.misses,
        }


def load(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def written_fact(result: WriteResult, data: FactInput) -> UUID:
    wanted = data.object.entity if data.object is not None else None
    for view in result.facts:
        if view.predicate == data.predicate and view.object.display == wanted:
            return view.id
    raise RuntimeError(f"write for {data.subject} {data.predicate} returned no matching fact")


class Replay:
    def __init__(self, runtime: Runtime, project: Project, scope: ScopeRef) -> None:
        self.writes = WriteService(runtime)
        self.reads = ReadService(runtime)
        self.project = project
        self.scope = scope
        self.baseline = LatestWriteLog()

    def events(self, scenario: dict[str, Any]) -> dict[str, datetime]:
        keys: dict[str, UUID] = {}
        subjects: dict[str, tuple[str, str]] = {}
        marks: dict[str, datetime] = {}
        for event in scenario["events"]:
            op = event["op"]
            if op == "mark":
                marks[event["name"]] = datetime.now(UTC)
            elif op == "remember":
                data = FactInput.model_validate(event["fact"])
                result = self.writes.remember(self.project, self.scope, data, WriteContext(actor="drift-eval"))
                fact_id = written_fact(result, data)
                subject = data.subject or ""
                if "key" in event:
                    keys[event["key"]] = fact_id
                    subjects[event["key"]] = (subject, data.predicate)
                self.baseline.cardinality[(subject, data.predicate)] = str(data.cardinality)
                value = data.object.entity if data.object is not None and data.object.entity is not None else ""
                self.baseline.entries.append(Written(subject, data.predicate, value, datetime.now(UTC)))
            elif op == "correct":
                correction = CorrectionInput.model_validate(event["correction"])
                self.writes.correct(
                    self.project, self.scope, keys[event["target"]], correction, WriteContext(actor="drift-eval")
                )
                subject, predicate = subjects[event["target"]]
                value = correction.object.entity or ""
                self.baseline.entries.append(Written(subject, predicate, value, datetime.now(UTC)))
            elif op == "retract":
                self.writes.retract(
                    self.project,
                    self.scope,
                    keys[event["target"]],
                    RetractionInput.model_validate(event["retraction"]),
                    WriteContext(actor="drift-eval"),
                )
            else:
                raise ValueError(f"unknown event op {op!r} in scenario {scenario['id']}")
        return marks

    def answer(self, question: dict[str, Any], marks: dict[str, datetime], k: int) -> list[str]:
        known = marks[question["known_at_mark"]] if "known_at_mark" in question else None
        as_of = datetime.fromisoformat(question["as_of"]) if "as_of" in question else None
        response = self.reads.search(
            self.project,
            self.scope,
            SearchRequest(
                query=question["query"],
                time=TimeFilter(as_of=as_of, known_at=known),
                k=k,
                filters=FactFilter(predicates=[question["predicate"]]),
            ),
            WriteContext(actor="drift-eval"),
        )
        return sorted(
            {
                hit.fact.object.display
                for hit in response.hits
                if hit.fact.subject.name == question["subject"] and hit.fact.status is FactStatus.ASSERTED
            }
        )


def evaluate(runtime: Runtime, project: Project, scenarios: list[dict[str, Any]], k: int) -> dict[str, Any]:
    replay = Replay(runtime, project, ScopeRef(user="drift-eval"))
    marks = {scenario["id"]: replay.events(scenario) for scenario in scenarios}
    agentmem: dict[str, Tally] = defaultdict(Tally)
    baseline: dict[str, Tally] = defaultdict(Tally)
    for scenario in scenarios:
        for question in scenario["questions"]:
            label = (
                scenario["kind"]
                + (":as_of" if "as_of" in question else "")
                + (":known_at" if "known_at_mark" in question else "")
            )
            expected = sorted(question["expect"])
            got = replay.answer(question, marks[scenario["id"]], k)
            known = marks[scenario["id"]].get(question.get("known_at_mark", ""))
            naive = replay.baseline.answer(question["subject"], question["predicate"], known)
            detail = {"scenario": scenario["id"], "query": question["query"], "expected": expected}
            agentmem[label].add(got == expected, {**detail, "got": got})
            baseline[label].add(naive == expected, {**detail, "got": naive})

    def overall(tallies: dict[str, Tally]) -> dict[str, Any]:
        right = sum(tally.right for tally in tallies.values())
        total = sum(tally.total for tally in tallies.values())
        return {"right": right, "total": total, "accuracy": round(right / total, 4) if total else None}

    return {
        "agentmem": {"overall": overall(agentmem), "by_question": {key: agentmem[key].summary() for key in agentmem}},
        "latest_write_baseline": {
            "overall": overall(baseline),
            "by_question": {key: baseline[key].summary() for key in baseline},
        },
    }


def run(args: argparse.Namespace) -> dict[str, Any]:
    scenarios = load(args.scenarios)
    url = create_database(args.admin_url)
    settings = Settings.model_validate(
        {
            "database_url": url,
            "embedding": EmbeddingSettings(provider=args.embedder),
            "retrieval": RetrievalSettings(token_counter="utf8-bytes"),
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
        build_vector_index(runtime)
        with db.transaction() as conn:
            project = ensure_project(conn, "drift-eval")
        results = evaluate(runtime, project, scenarios, args.k)
        return {
            "scenarios_file": str(args.scenarios),
            "scenarios": len(scenarios),
            "questions": sum(len(scenario["questions"]) for scenario in scenarios),
            "k": args.k,
            "embedder": runtime.embedder.model_id,
            "baseline": "every write appended to a log; answers take the most recently written value for "
            "single-valued predicates and every value ever written for multi-valued ones; no valid time, "
            "trust or retraction handling",
            "results": results,
            "environment": environment(url),
        }
    finally:
        db.close()
        if not args.keep:
            drop_database(args.admin_url, url)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="replay drift scenarios and score answers against expectations")
    parser.add_argument("--scenarios", type=Path, required=True)
    parser.add_argument("--k", type=int, default=10)
    parser.add_argument("--embedder", default="hashing", choices=["hashing", "fastembed", "openai_compatible"])
    parser.add_argument(
        "--admin-url",
        default=os.environ.get("AGENTMEM_TEST_ADMIN_URL", "postgresql://agentmem:agentmem@localhost:5432/postgres"),
    )
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    result = run(args)
    text = json.dumps(result, indent=2, default=str)
    print(text)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
