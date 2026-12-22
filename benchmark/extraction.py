from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from agentmem_server.config import EmbeddingSettings, ExtractionSettings, RetrievalSettings, Settings
from agentmem_server.db.pool import Database
from agentmem_server.domain.enums import (
    Cardinality,
    ClaimOrigin,
    EpisodeKind,
    FactStatus,
    Polarity,
    TimePrecision,
    ValueType,
)
from agentmem_server.domain.inputs import EpisodeInput, PredicateInput
from agentmem_server.domain.models import Model, ScopeRef, TimeFilter
from agentmem_server.domain.values import fold
from agentmem_server.embeddings.factory import build_embedder
from agentmem_server.extraction.base import ExtractedClaim, ExtractionRequest, Extractor, RelatedFact
from agentmem_server.extraction.factory import build_extractor
from agentmem_server.retrieval.tokens import build_counter
from agentmem_server.services.ingest import IngestService
from agentmem_server.services.predicates import PredicateService
from agentmem_server.services.runtime import Runtime
from agentmem_server.store import facts as fact_store
from agentmem_server.store.log import WriteContext
from agentmem_server.store.predicates import predicate_name
from agentmem_server.store.scopes import Project, ensure_project, resolve_visible

from benchmark.latency import create_database, drop_database, environment

GOLDEN = Path(__file__).parent / "scenarios" / "extraction-golden.json"


class LabelledClaim(Model):
    s: str
    st: str | None = None
    p: str
    e: str | None = None
    et: str | None = None
    v: str | None = None
    vt: ValueType = ValueType.STRING
    statement: str
    neg: bool = False
    replaces: str | None = None
    origin: ClaimOrigin = ClaimOrigin.STATED
    conf: float = 0.95
    prec: TimePrecision = TimePrecision.UNKNOWN
    start: str | None = None
    s_new: bool = False
    s_holds: str | None = None
    e_new: bool = False
    e_holds: str | None = None

    def to_claim(self, cardinality: Cardinality, text: str, related: Sequence[RelatedFact]) -> ExtractedClaim:
        return ExtractedClaim(
            subject=self.s,
            subject_type=self.st,
            subject_ref=_known_ref(related, self.s, self.s_holds),
            subject_is_new=self.s_new,
            predicate=self.p,
            cardinality=cardinality,
            object_entity=self.e,
            object_entity_type=self.et,
            object_ref=_known_ref(related, self.e, self.e_holds),
            object_is_new=self.e_new,
            object_value=self.v,
            value_type=ValueType.ENTITY if self.e is not None else self.vt,
            statement=self.statement,
            valid_from=self.start,
            valid_from_precision=self.prec,
            polarity=Polarity.NEGATE if self.neg else Polarity.ASSERT,
            replaces_value=self.replaces,
            origin=self.origin,
            confidence=self.conf,
            evidence=text,
        )


def _known_ref(related: Sequence[RelatedFact], name: str | None, holds: str | None) -> str | None:
    if name is None or holds is None:
        return None
    for fact in related:
        if fold(fact.subject) == fold(name) and fold(fact.value) == fold(holds):
            return fact.subject_ref
    return None


class LabelledEpisode(Model):
    at: datetime
    text: str
    kind: EpisodeKind = EpisodeKind.USER_MESSAGE
    author: str | None = None
    claims: list[LabelledClaim]


class Expectation(Model):
    s: str
    p: str
    as_of: str | None = None
    values: list[str]


class Case(Model):
    id: str
    category: str
    author: str
    predicates: dict[str, Cardinality]
    episodes: list[LabelledEpisode]
    expect: list[Expectation]
    limitation: str | None = None


def load_cases(path: Path = GOLDEN) -> list[Case]:
    raw = json.loads(path.read_text())
    return [Case.model_validate(_rename_start(item)) for item in raw]


def _rename_start(item: dict[str, Any]) -> dict[str, Any]:
    for episode in item["episodes"]:
        for claim in episode["claims"]:
            if "from" in claim:
                claim["start"] = claim.pop("from")
    return item


class LabelledExtractor:
    def __init__(self) -> None:
        self.script: dict[str, list[tuple[LabelledClaim, Cardinality]]] = {}

    @property
    def version(self) -> str:
        return "golden-labels/1"

    def load(self, case: Case) -> None:
        self.script = {
            episode.text: [(claim, case.predicates[claim.p]) for claim in episode.claims] for episode in case.episodes
        }

    def claims(self, text: str, related: Sequence[RelatedFact] = ()) -> list[ExtractedClaim]:
        return [label.to_claim(cardinality, text, related) for label, cardinality in self.script.get(text, [])]

    def extract(self, request: ExtractionRequest) -> list[ExtractedClaim]:
        return self.claims(request.content, request.related_facts)


class RecordingExtractor:
    def __init__(self, inner: Extractor) -> None:
        self.inner = inner
        self.seen: dict[str, list[ExtractedClaim]] = {}

    @property
    def version(self) -> str:
        return self.inner.version

    def extract(self, request: ExtractionRequest) -> list[ExtractedClaim]:
        claims = self.inner.extract(request)
        self.seen[request.content] = claims
        return claims


def _day_end(day: str) -> datetime:
    return datetime.fromisoformat(day).replace(tzinfo=UTC) + timedelta(days=1, microseconds=-1)


def held_values(runtime: Runtime, project: Project, scope: ScopeRef, expectation: Expectation) -> list[str]:
    time = TimeFilter(as_of=_day_end(expectation.as_of)) if expectation.as_of else TimeFilter()
    with runtime.db.read(project.id) as conn:
        visible = resolve_visible(conn, project, scope, create=False)
        facts = fact_store.query_facts(
            conn,
            visible,
            time,
            entity_id=None,
            predicate=predicate_name(expectation.p),
            statuses=None,
            limit=1000,
            offset=0,
        )
    wanted = fold(expectation.s)
    return sorted(
        {
            fact.object.display
            for fact in facts
            if fact.status is FactStatus.ASSERTED and fold(fact.subject.name) == wanted
        },
        key=fold,
    )


def check(runtime: Runtime, project: Project, scope: ScopeRef, case: Case) -> list[dict[str, Any]]:
    failures: list[dict[str, Any]] = []
    for expectation in case.expect:
        held = held_values(runtime, project, scope, expectation)
        if sorted(fold(value) for value in held) != sorted(fold(value) for value in expectation.values):
            failures.append(
                {
                    "subject": expectation.s,
                    "predicate": expectation.p,
                    "as_of": expectation.as_of,
                    "wanted": expectation.values,
                    "held": held,
                }
            )
    return failures


def replay(runtime: Runtime, case: Case) -> list[dict[str, Any]]:
    with runtime.db.transaction(system=True) as conn:
        project = ensure_project(conn, f"golden-{case.id}-{uuid.uuid4().hex[:8]}")
    ctx = WriteContext(actor="golden")
    predicates = PredicateService(runtime)
    for name, cardinality in case.predicates.items():
        predicates.register(project, PredicateInput(name=name, cardinality=cardinality), ctx)
    scope = ScopeRef(user=case.author)
    ingest = IngestService(runtime)
    for episode in case.episodes:
        ingest.ingest(
            project,
            scope,
            EpisodeInput(
                kind=episode.kind,
                content=episode.text,
                author=episode.author or case.author,
                occurred_at=episode.at,
            ),
            ctx,
        )
    return check(runtime, project, scope, case)


def claim_key(subject: str, predicate: str, obj: str | None, polarity: Polarity) -> tuple[str, str, str, str]:
    return (fold(subject), predicate_name(predicate), fold(obj or ""), polarity.value)


def _start_matches(labelled: LabelledClaim, predicted: ExtractedClaim) -> bool:
    if labelled.start is None:
        return True
    if predicted.valid_from is None:
        return False
    width = {TimePrecision.YEAR: 4, TimePrecision.MONTH: 7}.get(labelled.prec, 10)
    return predicted.valid_from[:width] == labelled.start[:width]


def score_claims(case: Case, seen: dict[str, list[ExtractedClaim]]) -> dict[str, int]:
    tally = {"labelled": 0, "predicted": 0, "matched": 0, "dated": 0, "dated_right": 0}
    for episode in case.episodes:
        predicted = seen.get(episode.text, [])
        labelled = {
            claim_key(claim.s, claim.p, claim.e or claim.v, Polarity.NEGATE if claim.neg else Polarity.ASSERT): claim
            for claim in episode.claims
        }
        tally["labelled"] += len(labelled)
        tally["predicted"] += len(predicted)
        for claim in predicted:
            key = claim_key(claim.subject, claim.predicate, claim.object_entity or claim.object_value, claim.polarity)
            match = labelled.pop(key, None)
            if match is None:
                continue
            tally["matched"] += 1
            if match.start is not None:
                tally["dated"] += 1
                tally["dated_right"] += int(_start_matches(match, claim))
    return tally


def build_runtime(url: str, extractor: Extractor) -> Runtime:
    settings = Settings.model_validate(
        {
            "database_url": url,
            "embedding": EmbeddingSettings(provider="hashing"),
            "retrieval": RetrievalSettings(token_counter="utf8-bytes"),
        }
    )
    db = Database(settings)
    db.open()
    return Runtime(
        db=db,
        settings=settings,
        embedder=build_embedder(settings.embedding),
        extractor=extractor,
        counter=build_counter(settings.retrieval.token_counter),
    )


def run(url: str, cases: Sequence[Case], model: bool) -> dict[str, Any]:
    labels = LabelledExtractor()
    recorder: RecordingExtractor | None = None
    if model:
        built = build_extractor(ExtractionSettings())
        if built is None:
            raise SystemExit("set AGENTMEM_EXTRACTION_PROVIDER and its key to score a model")
        recorder = RecordingExtractor(built)
    runtime = build_runtime(url, recorder if recorder is not None else labels)
    by_category: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    failures: dict[str, list[dict[str, Any]]] = {}
    try:
        for case in cases:
            labels.load(case)
            failed = replay(runtime, case)
            bucket = by_category[case.category]
            bucket["cases"] += 1
            bucket["expectations"] += len(case.expect)
            bucket["expectations_met"] += len(case.expect) - len(failed)
            if failed:
                failures[case.id] = failed
            if recorder is not None:
                for name, count in score_claims(case, recorder.seen).items():
                    bucket[name] += count
    finally:
        runtime.db.close()
    totals: dict[str, int] = defaultdict(int)
    for bucket in by_category.values():
        for name, count in bucket.items():
            totals[name] += count
    summary: dict[str, Any] = {
        "cases": len(cases),
        "episodes": sum(len(case.episodes) for case in cases),
        "labelled_claims": sum(len(episode.claims) for case in cases for episode in case.episodes),
        "extractor": recorder.version if recorder is not None else labels.version,
        "state_accuracy": round(totals["expectations_met"] / totals["expectations"], 4),
        "by_category": {name: dict(bucket) for name, bucket in sorted(by_category.items())},
        "failures": failures,
        "known_limitations": {case.id: case.limitation for case in cases if case.limitation},
    }
    if recorder is not None:
        summary["claim_precision"] = round(totals["matched"] / totals["predicted"], 4) if totals["predicted"] else None
        summary["claim_recall"] = round(totals["matched"] / totals["labelled"], 4) if totals["labelled"] else None
        summary["start_date_accuracy"] = round(totals["dated_right"] / totals["dated"], 4) if totals["dated"] else None
    return summary


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="replay or score extraction against the hand-labelled conversation set"
    )
    parser.add_argument(
        "--admin-url",
        default=os.environ.get("AGENTMEM_TEST_ADMIN_URL", "postgresql://agentmem:agentmem@localhost:5432/postgres"),
    )
    parser.add_argument("--cases", type=Path, default=GOLDEN)
    parser.add_argument("--model", action="store_true", help="extract with the configured model instead of the labels")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    url = create_database(args.admin_url)
    try:
        summary = run(url, load_cases(args.cases), args.model)
        summary["recorded_at"] = datetime.now(UTC).isoformat()
        summary["environment"] = environment(url)
    finally:
        drop_database(args.admin_url, url)
    text = json.dumps(summary, indent=2, default=str)
    if args.out:
        args.out.write_text(text + "\n")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
