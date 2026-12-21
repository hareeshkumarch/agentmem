from __future__ import annotations

import argparse
import json
import time
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from agentmem_server.config import RetrievalSettings, Settings, get_settings
from agentmem_server.db.pool import Database
from agentmem_server.domain.enums import EpisodeKind
from agentmem_server.domain.inputs import EpisodeInput
from agentmem_server.domain.models import ScopeRef
from agentmem_server.domain.reads import ContextRequest
from agentmem_server.embeddings.factory import build_embedder
from agentmem_server.extraction.factory import build_extractor
from agentmem_server.retrieval.tokens import build_counter
from agentmem_server.services.indexing import build_vector_index
from agentmem_server.services.ingest import IngestService
from agentmem_server.services.reads import ReadService
from agentmem_server.services.runtime import Runtime
from agentmem_server.store.log import WriteContext
from agentmem_server.store.scopes import Project, ensure_project
from pydantic import BaseModel

from benchmark.latency import Timing, create_database, drop_database, environment

SESSION_PREFIX = "session_"
DATE_SUFFIX = "_date_time"
SESSION_TIME_FORMAT = "%I:%M %p on %d %B, %Y"
ADVERSARIAL_CATEGORY = 5

ANSWER_RULES = (
    "You answer a question about a long conversation between two people. You only see the memory notes below, "
    "which were taken from that conversation. Each note may carry the date it was true from. Answer in as few "
    "words as possible. Give dates as day, month and year when the notes allow it. If the notes do not contain "
    "the answer, reply exactly: not in memory."
)
JUDGE_RULES = (
    "You grade an answer to a question against the gold answer. Mark it correct when it states the same fact as "
    "the gold answer, even if worded differently, shorter, or with a date written another way. Mark it wrong when "
    "it is missing, contradicts the gold answer, or names a different time, place, person or thing."
)


@dataclass(frozen=True)
class Turn:
    speaker: str
    text: str
    caption: str | None


@dataclass(frozen=True)
class Session:
    number: int
    at: datetime
    turns: tuple[Turn, ...]


@dataclass(frozen=True)
class Question:
    text: str
    answer: str
    category: int


@dataclass(frozen=True)
class Conversation:
    sample_id: str
    sessions: tuple[Session, ...]
    questions: tuple[Question, ...]


@dataclass(frozen=True)
class Reply:
    text: str
    input_tokens: int
    output_tokens: int


@dataclass(frozen=True)
class Verdict:
    correct: bool
    input_tokens: int
    output_tokens: int


class Answerer(Protocol):
    def answer(self, question: str, memory: str) -> Reply: ...


class Judge(Protocol):
    def judge(self, question: str, gold: str, predicted: str) -> Verdict: ...


class JudgeResult(BaseModel):
    correct: bool


def parse_session_time(raw: str) -> datetime:
    return datetime.strptime(raw.strip(), SESSION_TIME_FORMAT).replace(tzinfo=UTC)


def _session_numbers(conversation: dict[str, Any]) -> list[int]:
    numbers: list[int] = []
    for key in conversation:
        if not key.startswith(SESSION_PREFIX) or key.endswith(DATE_SUFFIX):
            continue
        suffix = key.removeprefix(SESSION_PREFIX)
        if suffix.isdigit():
            numbers.append(int(suffix))
    return sorted(numbers)


def load(path: Path) -> list[Conversation]:
    loaded: list[Conversation] = []
    for sample in json.loads(path.read_text()):
        raw = sample["conversation"]
        sessions = tuple(
            Session(
                number=number,
                at=parse_session_time(raw[f"{SESSION_PREFIX}{number}{DATE_SUFFIX}"]),
                turns=tuple(
                    Turn(speaker=turn["speaker"], text=turn["text"], caption=turn.get("blip_caption"))
                    for turn in raw[f"{SESSION_PREFIX}{number}"]
                ),
            )
            for number in _session_numbers(raw)
            if raw[f"{SESSION_PREFIX}{number}"]
        )
        questions = tuple(
            Question(text=item["question"], answer=str(item["answer"]), category=int(item["category"]))
            for item in sample["qa"]
            if int(item["category"]) != ADVERSARIAL_CATEGORY and "answer" in item
        )
        loaded.append(Conversation(sample_id=str(sample["sample_id"]), sessions=sessions, questions=questions))
    return loaded


def episode_text(session: Session) -> str:
    lines = []
    for turn in session.turns:
        shared = f" [shares a photo: {turn.caption}]" if turn.caption else ""
        lines.append(f"{turn.speaker}: {turn.text}{shared}")
    return "\n".join(lines)


@dataclass
class Tally:
    right: Counter[int] = field(default_factory=Counter)
    total: Counter[int] = field(default_factory=Counter)
    tokens: Counter[str] = field(default_factory=Counter)
    context_tokens: list[int] = field(default_factory=list)
    misses: list[dict[str, str]] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        right, total = sum(self.right.values()), sum(self.total.values())
        return {
            "overall": {"right": right, "total": total, "score": round(right / total, 4) if total else None},
            "by_category": {
                str(category): {
                    "right": self.right[category],
                    "total": self.total[category],
                    "score": round(self.right[category] / self.total[category], 4),
                }
                for category in sorted(self.total)
            },
            "mean_context_tokens": round(sum(self.context_tokens) / len(self.context_tokens), 1)
            if self.context_tokens
            else None,
            "model_tokens": dict(self.tokens),
            "examples_missed": self.misses[:20],
        }


def ingest(runtime: Runtime, project: Project, conversation: Conversation) -> Timing:
    service = IngestService(runtime)
    scope = ScopeRef(user=conversation.sample_id)
    timing = Timing("ingest", [])
    for session in conversation.sessions:
        started = time.perf_counter()
        service.ingest(
            project,
            scope,
            EpisodeInput(
                kind=EpisodeKind.DOCUMENT,
                content=episode_text(session),
                occurred_at=session.at,
                metadata={"benchmark": "locomo", "session": session.number},
            ),
            WriteContext(actor="locomo", run_id=f"locomo-{conversation.sample_id}", step=session.number),
        )
        timing.samples.append(time.perf_counter() - started)
    return timing


def answer_all(
    reads: ReadService,
    project: Project,
    conversation: Conversation,
    answerer: Answerer,
    judge: Judge,
    token_budget: int,
    limit: int | None,
    tally: Tally,
    timing: Timing,
) -> None:
    scope = ScopeRef(user=conversation.sample_id)
    for question in conversation.questions[:limit]:
        started = time.perf_counter()
        context = reads.context(
            project, scope, ContextRequest(query=question.text, token_budget=token_budget), WriteContext(actor="locomo")
        )
        timing.samples.append(time.perf_counter() - started)
        reply = answerer.answer(question.text, context.text)
        verdict = judge.judge(question.text, question.answer, reply.text)
        tally.total[question.category] += 1
        tally.right[question.category] += verdict.correct
        tally.context_tokens.append(context.tokens)
        tally.tokens.update(
            {
                "answer_input": reply.input_tokens,
                "answer_output": reply.output_tokens,
                "judge_input": verdict.input_tokens,
                "judge_output": verdict.output_tokens,
            }
        )
        if not verdict.correct:
            tally.misses.append({"question": question.text, "gold": question.answer, "answer": reply.text})


class AnthropicModel:
    def __init__(self, model: str) -> None:
        import anthropic

        self._anthropic = anthropic
        self._client = anthropic.Anthropic()
        self._model = model
        self._judge_format = {"type": "json_schema", "schema": anthropic.transform_schema(JudgeResult)}

    def _create(self, system: str, content: str, output_config: dict[str, Any] | None) -> Any:
        kwargs: dict[str, Any] = {
            "model": self._model,
            "max_tokens": 4096,
            "system": system,
            "messages": [{"role": "user", "content": content}],
            "betas": ["server-side-fallback-2026-07-01"],
            "fallbacks": "default",
        }
        if output_config is not None:
            kwargs["output_config"] = output_config
        response = self._client.beta.messages.create(**kwargs)
        if response.stop_reason == "refusal":
            raise RuntimeError(f"the model declined: {response.stop_details}")
        if response.stop_reason == "max_tokens":
            raise RuntimeError("the model reply was cut off")
        return response

    def answer(self, question: str, memory: str) -> Reply:
        response = self._create(ANSWER_RULES, f"{memory}\n\nQuestion: {question}", None)
        text = "".join(block.text for block in response.content if block.type == "text").strip()
        return Reply(text, response.usage.input_tokens, response.usage.output_tokens)

    def judge(self, question: str, gold: str, predicted: str) -> Verdict:
        response = self._create(
            JUDGE_RULES,
            f"Question: {question}\nGold answer: {gold}\nAnswer to grade: {predicted}",
            {"format": self._judge_format},
        )
        text = "".join(block.text for block in response.content if block.type == "text")
        verdict = JudgeResult.model_validate_json(text)
        return Verdict(verdict.correct, response.usage.input_tokens, response.usage.output_tokens)


def run(
    conversations: Sequence[Conversation],
    runtime: Runtime,
    project: Project,
    answerer: Answerer,
    judge: Judge,
    token_budget: int,
    questions_per_conversation: int | None,
) -> dict[str, Any]:
    reads = ReadService(runtime)
    ingest_timing = Timing("ingest", [])
    read_timing = Timing("context", [])
    tally = Tally()
    for conversation in conversations:
        ingest_timing.samples.extend(ingest(runtime, project, conversation).samples)
    for conversation in conversations:
        answer_all(
            reads,
            project,
            conversation,
            answerer,
            judge,
            token_budget,
            questions_per_conversation,
            tally,
            read_timing,
        )
    return {
        "conversations": len(conversations),
        "sessions": sum(len(conversation.sessions) for conversation in conversations),
        "excluded_category": ADVERSARIAL_CATEGORY,
        "token_budget": token_budget,
        "ingest_per_session": ingest_timing.summary(),
        "context": read_timing.summary(),
        **tally.summary(),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="run LoCoMo end to end: extract, store, retrieve, answer and grade")
    parser.add_argument("--data", type=Path, required=True, help="locomo10.json from the LoCoMo repository")
    parser.add_argument("--admin-url", default="postgresql://agentmem:agentmem@localhost:5432/postgres")
    parser.add_argument("--conversations", type=int, default=10)
    parser.add_argument("--questions-per-conversation", type=int)
    parser.add_argument("--token-budget", type=int, default=2000)
    parser.add_argument("--answer-model", default="claude-opus-5-5")
    parser.add_argument("--judge-model", default="claude-opus-5-5")
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    base = get_settings()
    if base.extraction.provider == "none":
        raise SystemExit("set AGENTMEM_EXTRACTION_PROVIDER and its key: LoCoMo needs extraction")
    url = create_database(args.admin_url)
    settings = Settings.model_validate(
        {
            "database_url": url,
            "embedding": base.embedding,
            "extraction": base.extraction,
            "retrieval": RetrievalSettings(token_counter=base.retrieval.token_counter, vector_index_min_rows=0),
        }
    )
    db = Database(settings)
    db.open()
    runtime = Runtime(
        db=db,
        settings=settings,
        embedder=build_embedder(settings.embedding),
        extractor=build_extractor(settings.extraction),
        counter=build_counter(settings.retrieval.token_counter),
    )
    try:
        with db.transaction() as conn:
            project = ensure_project(conn, "locomo")
        build_vector_index(runtime)
        conversations = load(args.data)[: args.conversations]
        result = {
            "recorded_at": datetime.now(UTC).isoformat(),
            "embedder": runtime.embedder.model_id,
            "extractor": runtime.extractor.version if runtime.extractor is not None else None,
            "answer_model": args.answer_model,
            "judge_model": args.judge_model,
            **run(
                conversations,
                runtime,
                project,
                AnthropicModel(args.answer_model),
                AnthropicModel(args.judge_model),
                args.token_budget,
                args.questions_per_conversation,
            ),
            "environment": environment(url),
        }
        print(json.dumps(result, indent=2))
        if args.out is not None:
            args.out.write_text(json.dumps(result, indent=2) + "\n")
    finally:
        db.close()
        if not args.keep:
            drop_database(args.admin_url, url)


if __name__ == "__main__":
    main()
