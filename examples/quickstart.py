from __future__ import annotations

import argparse
import os
import sys
import uuid
from datetime import UTC, datetime

from agentmem import AgentMemError, Memory

PERSON = "Asha"
FIRST_CITY = "Pune"
SECOND_CITY = "Hyderabad"
MOVED_ON = datetime(2026, 12, 2, tzinfo=UTC)
LIVED_SINCE = datetime(2025, 1, 1, tzinfo=UTC)
BEFORE_MOVE = datetime(2026, 11, 1, tzinfo=UTC)
PREFERENCE = "tea over coffee"
QUESTION = f"Where does {PERSON} live?"


def _period(start: datetime | None, end: datetime | None) -> str:
    since = start.date().isoformat() if start else "unknown start"
    until = end.date().isoformat() if end else "now"
    return f"{since} to {until}"


def tour(mem: Memory) -> list[str]:
    lines: list[str] = []
    mem.remember_fact(PERSON, "lives_in", entity=FIRST_CITY, cardinality="one", valid_from=LIVED_SINCE)
    moved = mem.remember_fact(PERSON, "lives_in", entity=SECOND_CITY, cardinality="one", valid_from=MOVED_ON)
    lines.append("write: " + ", ".join(f"{change.rule} ({change.explanation})" for change in moved.changes))
    mem.remember_fact(PERSON, "prefers", value=PREFERENCE, cardinality="many")

    now = mem.search(QUESTION, k=1, predicates=["lives_in"])
    lines.append("now: " + now[0].fact.statement)
    then = mem.search(QUESTION, k=1, predicates=["lives_in"], as_of=BEFORE_MOVE)
    lines.append(f"on {BEFORE_MOVE.date()}: " + then[0].fact.statement)

    block = mem.context(f"What do I know about {PERSON}?", token_budget=300)
    lines.append(f"context ({block.tokens} tokens):")
    lines.extend("  " + line for line in block.text.splitlines())

    timeline = mem.timeline(now[0].fact.subject.id)
    believed = [fact for fact in timeline.facts if fact.superseded_at is None]
    lines.append(f"timeline of {timeline.entity.name}, as the store believes it now:")
    lines.extend(f"  {fact.statement}: {_period(fact.valid_from, fact.valid_to)}" for fact in believed)
    lines.append(f"  plus {len(timeline.facts) - len(believed)} earlier belief(s) kept for audit")

    report = mem.forget(entity=FIRST_CITY, reason="quick start clean-up")
    lines.append(f"forget {FIRST_CITY}: verified={report.verified}, deleted={report.deleted}")
    try:
        mem.remember_fact(PERSON, "lives_in", entity=FIRST_CITY, cardinality="one", valid_from=LIVED_SINCE)
    except AgentMemError as refused:
        lines.append(f"writing it again is refused: {refused.code}")
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="A short tour of agentmem that needs no model API key.")
    parser.add_argument("--url", default=os.environ.get("AGENTMEM_URL", "http://localhost:8000"))
    parser.add_argument("--key", default=os.environ.get("AGENTMEM_API_KEY"))
    parser.add_argument("--user", default="quickstart-" + uuid.uuid4().hex[:8])
    args = parser.parse_args(argv)
    if not args.key:
        print("set AGENTMEM_API_KEY or pass --key (agentmem-server create-project prints one)", file=sys.stderr)
        return 2
    with Memory(args.url, api_key=args.key, user=args.user, agent="quickstart") as mem:
        for line in tour(mem):
            print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
