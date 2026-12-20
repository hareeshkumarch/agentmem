from __future__ import annotations

import argparse
import json
import random
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

FIRST = ["Asha", "Ben", "Chen", "Dara", "Eli", "Farah", "Gopal", "Hana", "Ivan", "Jia", "Kofi", "Lena"]
LAST = ["Rao", "Smith", "Okafor", "Silva", "Kim", "Novak", "Haddad", "Mehta", "Ito", "Byrne"]
CITIES = ["Hyderabad", "Pune", "Lisbon", "Nairobi", "Osaka", "Denver", "Leeds", "Recife", "Hanoi", "Gdansk"]
COMPANIES = ["Northwind", "Contoso", "Globex", "Initech", "Umbrella", "Hooli", "Vandelay", "Stark Labs"]
HOBBIES = ["chess", "cycling", "pottery", "jazz", "sailing", "baking", "astronomy", "climbing", "poetry"]
START = datetime(2026, 1, 1, tzinfo=UTC)

Scenario = dict[str, Any]


def day(offset: float) -> str:
    return (START + timedelta(days=offset)).isoformat()


def fact(subject: str, predicate: str, value: str, cardinality: str, **extra: Any) -> dict[str, Any]:
    return {
        "subject": subject,
        "predicate": predicate,
        "cardinality": cardinality,
        "object": {"entity": value},
        "source_kind": "user_message",
        **extra,
    }


def question(subject: str, predicate: str, query: str, expect: Sequence[str], **time: str) -> dict[str, Any]:
    return {"subject": subject, "predicate": predicate, "query": query, "expect": sorted(expect), **time}


def moves(rng: random.Random, subject: str) -> Scenario:
    a, b, c = rng.sample(CITIES, 3)
    return {
        "events": [
            {"op": "remember", "fact": fact(subject, "lives_in", a, "one", valid_from=day(0))},
            {"op": "remember", "fact": fact(subject, "lives_in", b, "one", valid_from=day(30))},
            {"op": "remember", "fact": fact(subject, "lives_in", c, "one", valid_from=day(60))},
        ],
        "questions": [
            question(subject, "lives_in", f"where does {subject} live", [c]),
            question(subject, "lives_in", f"where did {subject} live", [b], as_of=day(45)),
            question(subject, "lives_in", f"where did {subject} live", [], as_of=day(-10)),
        ],
    }


def late_news(rng: random.Random, subject: str) -> Scenario:
    a, b, c = rng.sample(CITIES, 3)
    return {
        "events": [
            {"op": "remember", "fact": fact(subject, "lives_in", a, "one", valid_from=day(0))},
            {"op": "remember", "fact": fact(subject, "lives_in", c, "one", valid_from=day(60))},
            {"op": "remember", "fact": fact(subject, "lives_in", b, "one", valid_from=day(30))},
        ],
        "questions": [
            question(subject, "lives_in", f"where does {subject} live", [c]),
            question(subject, "lives_in", f"where did {subject} live", [b], as_of=day(45)),
        ],
    }


def retraction(rng: random.Random, subject: str) -> Scenario:
    company = rng.choice(COMPANIES)
    return {
        "events": [
            {"op": "remember", "key": "job", "fact": fact(subject, "works_at", company, "one", valid_from=day(0))},
            {"op": "retract", "target": "job", "retraction": {"reason": "said by mistake"}},
        ],
        "questions": [question(subject, "works_at", f"where does {subject} work", [])],
    }


def trust(rng: random.Random, subject: str) -> Scenario:
    stated, guessed = rng.sample(COMPANIES, 2)
    return {
        "events": [
            {"op": "remember", "fact": fact(subject, "works_at", stated, "one", valid_from=day(0))},
            {
                "op": "remember",
                "fact": fact(subject, "works_at", guessed, "one", valid_from=day(10), source_kind="agent_message"),
            },
        ],
        "questions": [question(subject, "works_at", f"where does {subject} work", [stated])],
    }


def many_with_retraction(rng: random.Random, subject: str) -> Scenario:
    hobbies = rng.sample(HOBBIES, 3)
    return {
        "events": [
            *(
                {"op": "remember", "key": hobby, "fact": fact(subject, "enjoys", hobby, "many", valid_from=day(index))}
                for index, hobby in enumerate(hobbies)
            ),
            {"op": "retract", "target": hobbies[1], "retraction": {"reason": "stopped"}},
        ],
        "questions": [question(subject, "enjoys", f"what does {subject} enjoy", [hobbies[0], hobbies[2]])],
    }


def correction(rng: random.Random, subject: str) -> Scenario:
    wrong, right = rng.sample(COMPANIES, 2)
    return {
        "events": [
            {"op": "remember", "key": "job", "fact": fact(subject, "works_at", wrong, "one", valid_from=day(0))},
            {"op": "correct", "target": "job", "correction": {"object": {"entity": right}}},
        ],
        "questions": [question(subject, "works_at", f"where does {subject} work", [right])],
    }


def known_at(rng: random.Random, subject: str) -> Scenario:
    before, after = rng.sample(CITIES, 2)
    return {
        "events": [
            {"op": "remember", "fact": fact(subject, "lives_in", before, "one", valid_from=day(0))},
            {"op": "mark", "name": "told"},
            {"op": "remember", "fact": fact(subject, "lives_in", after, "one", valid_from=day(20))},
        ],
        "questions": [
            question(subject, "lives_in", f"where does {subject} live", [after]),
            question(subject, "lives_in", f"where did we think {subject} lived", [before], known_at_mark="told"),
        ],
    }


def restated_late_news(rng: random.Random, subject: str) -> Scenario:
    a, b = rng.sample(CITIES, 2)
    return {
        "events": [
            {"op": "remember", "fact": fact(subject, "lives_in", a, "one", valid_from=day(0))},
            {"op": "remember", "fact": fact(subject, "lives_in", a, "one", valid_from=day(60))},
            {"op": "remember", "fact": fact(subject, "lives_in", b, "one", valid_from=day(30))},
        ],
        "questions": [
            question(subject, "lives_in", f"where does {subject} live", [a]),
            question(subject, "lives_in", f"where did {subject} live", [b], as_of=day(45)),
        ],
    }


def early_ending(rng: random.Random, subject: str) -> Scenario:
    company = rng.choice(COMPANIES)
    return {
        "events": [
            {"op": "remember", "fact": fact(subject, "works_at", company, "one", valid_from=day(60), negate=True)},
            {"op": "remember", "fact": fact(subject, "works_at", company, "one", valid_from=day(0))},
        ],
        "questions": [
            question(subject, "works_at", f"where does {subject} work", []),
            question(subject, "works_at", f"where did {subject} work", [company], as_of=day(30)),
        ],
    }


def mistaken_move(rng: random.Random, subject: str) -> Scenario:
    home, mistake = rng.sample(CITIES, 2)
    return {
        "events": [
            {"op": "remember", "fact": fact(subject, "lives_in", home, "one", valid_from=day(0))},
            {"op": "remember", "key": "move", "fact": fact(subject, "lives_in", mistake, "one", valid_from=day(30))},
            {"op": "retract", "target": "move", "retraction": {"reason": "said by mistake"}},
        ],
        "questions": [
            question(subject, "lives_in", f"where does {subject} live", [home]),
            question(subject, "lives_in", f"where did {subject} live", [home], as_of=day(45)),
        ],
    }


def late_trusted(rng: random.Random, subject: str) -> Scenario:
    stated, guessed = rng.sample(COMPANIES, 2)
    return {
        "events": [
            {
                "op": "remember",
                "fact": fact(subject, "works_at", guessed, "one", valid_from=day(30), source_kind="agent_message"),
            },
            {"op": "remember", "fact": fact(subject, "works_at", stated, "one", valid_from=day(0))},
        ],
        "questions": [
            question(subject, "works_at", f"where does {subject} work", [stated]),
            question(subject, "works_at", f"where did {subject} work", [stated], as_of=day(45)),
        ],
    }


def retracted_statement(rng: random.Random, subject: str) -> Scenario:
    stated, guessed = rng.sample(COMPANIES, 2)
    return {
        "events": [
            {"op": "remember", "key": "stated", "fact": fact(subject, "works_at", stated, "one", valid_from=day(0))},
            {
                "op": "remember",
                "fact": fact(subject, "works_at", guessed, "one", valid_from=day(30), source_kind="agent_message"),
            },
            {"op": "retract", "target": "stated", "retraction": {"reason": "said by mistake"}},
        ],
        "questions": [
            question(subject, "works_at", f"where does {subject} work", [guessed]),
            question(subject, "works_at", f"where did {subject} work", [], as_of=day(15)),
        ],
    }


def many_taken_up_again(rng: random.Random, subject: str) -> Scenario:
    kept, other = rng.sample(HOBBIES, 2)
    return {
        "events": [
            {"op": "remember", "fact": fact(subject, "enjoys", kept, "many", valid_from=day(0))},
            {"op": "remember", "fact": fact(subject, "enjoys", other, "many", valid_from=day(0))},
            {"op": "remember", "fact": fact(subject, "enjoys", kept, "many", valid_from=day(30))},
            {"op": "remember", "fact": fact(subject, "enjoys", kept, "many", valid_from=day(15), negate=True)},
        ],
        "questions": [
            question(subject, "enjoys", f"what does {subject} enjoy", sorted([kept, other])),
            question(subject, "enjoys", f"what did {subject} enjoy", [other], as_of=day(20)),
        ],
    }


KINDS: dict[str, Callable[[random.Random, str], Scenario]] = {
    "moves": moves,
    "late_news": late_news,
    "retraction": retraction,
    "trust": trust,
    "many_with_retraction": many_with_retraction,
    "correction": correction,
    "known_at": known_at,
    "restated_late_news": restated_late_news,
    "early_ending": early_ending,
    "mistaken_move": mistaken_move,
    "late_trusted": late_trusted,
    "retracted_statement": retracted_statement,
    "many_taken_up_again": many_taken_up_again,
}


def generate(per_kind: int, seed: int) -> list[Scenario]:
    rng = random.Random(seed)
    scenarios: list[Scenario] = []
    index = 0
    for kind, build in KINDS.items():
        for _ in range(per_kind):
            subject = f"{FIRST[index % len(FIRST)]} {LAST[(index // len(FIRST)) % len(LAST)]} {index}"
            scenarios.append({"id": f"{kind}-{index}", "kind": kind, **build(rng, subject)})
            index += 1
    return scenarios


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="write drift scenarios as JSON lines")
    parser.add_argument("--per-kind", type=int, default=20)
    parser.add_argument("--seed", type=int, default=11)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(scenario, sort_keys=True) for scenario in generate(args.per_kind, args.seed)]
    args.out.write_text("\n".join(lines) + "\n")
    print(f"wrote {len(lines)} scenarios to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
