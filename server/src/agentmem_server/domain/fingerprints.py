from __future__ import annotations

from enum import StrEnum

from agentmem_server.domain.values import content_hash, normalize_text


class FenceKind(StrEnum):
    EPISODE = "episode"
    STATEMENT = "statement"
    CLAIM = "claim"
    ENTITY = "entity"


def episode_fingerprint(content: str) -> str:
    return content_hash("episode", normalize_text(content))


def statement_fingerprint(statement: str) -> str:
    return content_hash("statement", normalize_text(statement))


def claim_fingerprint(subject: str, predicate: str, obj: str) -> str:
    return content_hash("claim", normalize_text(subject), predicate, normalize_text(obj))


def entity_fingerprint(name: str) -> str:
    return content_hash("entity", normalize_text(name))
