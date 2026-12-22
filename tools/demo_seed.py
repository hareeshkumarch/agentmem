from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime

from agentmem import Memory

USER = "hareesh"
RUN = "demo-chat"


def _day(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


def seed(api: str, key: str) -> None:
    with Memory(api, key, user=USER) as memory:
        memory.remember_fact(
            "Hareesh",
            "works_at",
            entity="Express Analytics",
            entity_type="company",
            cardinality="one",
            valid_from=_day("2024-12-01"),
            source_kind="user_message",
        )
        memory.remember_fact(
            "Hareesh",
            "works_with",
            entity="Asha Rao",
            entity_type="person",
            cardinality="many",
            valid_from=_day("2025-01-15"),
            source_kind="user_message",
        )
        memory.remember_fact(
            "Asha Rao",
            "reports_to",
            entity="Ravi Kumar",
            entity_type="person",
            cardinality="one",
            valid_from=_day("2025-01-15"),
            source_kind="user_message",
        )
        memory.remember_fact(
            "Asha R.",
            "located_in",
            entity="Bengaluru",
            entity_type="city",
            cardinality="one",
            valid_from=_day("2025-03-01"),
            source_kind="document",
        )
        memory.remember_fact(
            "Hareesh",
            "prefers_editor",
            value="VS Code",
            cardinality="one",
            valid_from=_day("2025-09-01"),
            source_kind="user_message",
        )
        memory.remember_fact(
            "Hareesh",
            "prefers_editor",
            value="Neovim",
            cardinality="one",
            valid_from=_day("2025-09-01"),
            source_kind="user_message",
        )
        memory.remember_fact(
            "Priya",
            "lives_in",
            entity="Chennai",
            entity_type="city",
            cardinality="one",
            valid_from=_day("2025-02-01"),
            source_kind="user_message",
        )
        memory.remember_fact(
            "Priyanka",
            "lives_in",
            entity="Pune",
            entity_type="city",
            cardinality="one",
            valid_from=_day("2025-04-01"),
            source_kind="user_message",
        )
        with memory.run(RUN) as run:
            run.remember_fact(
                "Hareesh",
                "lives_in",
                entity="Pune",
                entity_type="city",
                cardinality="one",
                valid_from=_day("2025-10-01"),
                source_kind="user_message",
                source_text="I live in Pune these days.",
            )
            run.search("where does Hareesh live")
            run.context("plan a weekend near home", token_budget=400)
            run.remember_fact(
                "Hareesh",
                "lives_in",
                entity="Hyderabad",
                entity_type="city",
                cardinality="one",
                valid_from=_day("2025-12-01"),
                source_kind="user_message",
                source_text="I moved to Hyderabad on 1 December.",
            )
            run.search("where does Hareesh live")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="seed the demo data that the inspector's end-to-end tests walk through"
    )
    parser.add_argument("--api", required=True)
    parser.add_argument("--key", required=True)
    args = parser.parse_args()
    seed(args.api, args.key)
    return 0


if __name__ == "__main__":
    sys.exit(main())
