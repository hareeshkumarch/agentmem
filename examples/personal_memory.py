from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from datetime import UTC, date, datetime

from agentmem import AgentMemError, Memory
from agentmem.models import Fact


def _day(text: str) -> datetime:
    return datetime.combine(date.fromisoformat(text), datetime.min.time(), tzinfo=UTC)


def _period(fact: Fact) -> str:
    since = fact.valid_from.date().isoformat() if fact.valid_from else "?"
    until = fact.valid_to.date().isoformat() if fact.valid_to else "now"
    return f"{since} to {until}"


def note(mem: Memory, args: argparse.Namespace) -> list[str]:
    target = {"entity": args.value} if args.entity else {"value": args.value}
    written = mem.remember_fact(
        args.subject,
        args.predicate,
        cardinality="one" if args.one else "many",
        valid_from=_day(args.since) if args.since else None,
        **target,
    )
    return [f"{change.rule}: {change.explanation}" for change in written.changes]


def tell(mem: Memory, args: argparse.Namespace) -> list[str]:
    written = mem.remember(args.text, occurred_at=_day(args.on) if args.on else None)
    if not written.facts:
        return ["kept the text; the extraction model found no facts in it"]
    return [f"{change.rule}: {fact.statement}" for change, fact in zip(written.changes, written.facts, strict=False)]


def ask(mem: Memory, args: argparse.Namespace) -> list[str]:
    block = mem.context(args.question, token_budget=args.budget)
    return block.text.splitlines() if block.text else ["memory has nothing on that yet"]


def recall(mem: Memory, args: argparse.Namespace) -> list[str]:
    hits = mem.search(args.question, as_of=_day(args.as_of) if args.as_of else None, k=args.k)
    return [f"{hit.fact.statement} ({_period(hit.fact)}; score {hit.score:.3f})" for hit in hits] or ["no matches"]


def forget(mem: Memory, args: argparse.Namespace) -> list[str]:
    if not args.yes:
        preview = mem.preview_forget(entity=args.name)
        lines = [f"would erase {len(preview.facts)} fact(s) and {len(preview.entities)} entit(ies):"]
        lines.extend("  " + fact.statement for fact in preview.facts)
        lines.append("run again with --yes to erase them for good")
        return lines
    report = mem.forget(entity=args.name, reason=args.reason)
    return [f"erased {report.deleted}; verified: {report.verified}", *report.limitations]


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description="A personal memory you can write to and question from the shell.")
    root.add_argument("--url", default=os.environ.get("AGENTMEM_URL", "http://localhost:8000"))
    root.add_argument("--key", default=os.environ.get("AGENTMEM_API_KEY"))
    root.add_argument("--user", default=os.environ.get("AGENTMEM_USER", "me"))
    commands = root.add_subparsers(dest="command", required=True)

    add = commands.add_parser("note", help="store one fact exactly as given; needs no model")
    add.add_argument("subject")
    add.add_argument("predicate")
    add.add_argument("value")
    add.add_argument("--entity", action="store_true", help="the value names a person, place or thing")
    add.add_argument("--one", action="store_true", help="only one value can be true at a time (where you live)")
    add.add_argument("--since", help="YYYY-MM-DD the fact became true")
    add.set_defaults(handler=note)

    said = commands.add_parser("tell", help="store free text and let the extraction model pull facts out")
    said.add_argument("text")
    said.add_argument("--on", help="YYYY-MM-DD the text was written")
    said.set_defaults(handler=tell)

    question = commands.add_parser("ask", help="print the memory block an assistant would get")
    question.add_argument("question")
    question.add_argument("--budget", type=int, default=600)
    question.set_defaults(handler=ask)

    find = commands.add_parser("recall", help="search facts, now or as they stood on a date")
    find.add_argument("question")
    find.add_argument("--as-of", help="YYYY-MM-DD to answer as of that day")
    find.add_argument("--k", type=int, default=5)
    find.set_defaults(handler=recall)

    erase = commands.add_parser("forget", help="erase a person, place or thing and everything about it")
    erase.add_argument("name")
    erase.add_argument("--yes", action="store_true", help="erase for real instead of showing what would go")
    erase.add_argument("--reason", default="asked from the personal memory script")
    erase.set_defaults(handler=forget)
    return root


def run(mem: Memory, argv: Sequence[str]) -> list[str]:
    args = parser().parse_args(argv)
    lines: list[str] = args.handler(mem, args)
    return lines


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if not args.key:
        print("set AGENTMEM_API_KEY or pass --key (agentmem-server create-project prints one)", file=sys.stderr)
        return 2
    with Memory(args.url, api_key=args.key, user=args.user) as mem:
        try:
            lines: list[str] = args.handler(mem, args)
        except AgentMemError as failed:
            print(failed, file=sys.stderr)
            return 1
    for line in lines:
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
