from __future__ import annotations

from enum import StrEnum


class ScopeKind(StrEnum):
    PROJECT = "project"
    USER = "user"
    AGENT = "agent"
    SESSION = "session"


SCOPE_ORDER: tuple[ScopeKind, ...] = (ScopeKind.PROJECT, ScopeKind.USER, ScopeKind.AGENT, ScopeKind.SESSION)


class EpisodeKind(StrEnum):
    USER_MESSAGE = "user_message"
    AGENT_MESSAGE = "agent_message"
    TOOL_RESULT = "tool_result"
    DOCUMENT = "document"
    MANUAL = "manual"


class Cardinality(StrEnum):
    ONE = "one"
    MANY = "many"


class PredicateOrigin(StrEnum):
    DECLARED = "declared"
    INFERRED = "inferred"


class FactStatus(StrEnum):
    ASSERTED = "asserted"
    CONTESTED = "contested"
    RETRACTED = "retracted"
    ENDED = "ended"


class EndReason(StrEnum):
    SUPERSEDED = "superseded"
    EXPIRED = "expired"
    NEGATED = "negated"
    RESTATED = "restated"


class DisplayStatus(StrEnum):
    ACTIVE = "active"
    SUPERSEDED = "superseded"
    EXPIRED = "expired"
    ENDED = "ended"
    CONTESTED = "contested"
    RETRACTED = "retracted"


class ValueType(StrEnum):
    STRING = "string"
    NUMBER = "number"
    BOOLEAN = "boolean"
    DATE = "date"
    ENTITY = "entity"


class TimePrecision(StrEnum):
    EXACT = "exact"
    DAY = "day"
    MONTH = "month"
    YEAR = "year"
    EPISODE_TIME = "episode_time"
    UNKNOWN = "unknown"


class ClaimOrigin(StrEnum):
    STATED = "stated"
    INFERRED = "inferred"


class Polarity(StrEnum):
    ASSERT = "assert"
    NEGATE = "negate"


class OperationKind(StrEnum):
    INSERT = "insert"
    REINFORCE = "reinforce"
    SUPERSEDE = "supersede"
    BACKFILL = "backfill"
    RESTATE = "restate"
    HOLD = "hold"
    CLOSE = "close"
    RETRACT = "retract"
    EXPIRE = "expire"
    ERASE = "erase"
    ERASE_OVERRIDE = "erase_override"
    NOOP = "noop"
    EPISODE = "episode"
    ENTITY_CREATE = "entity_create"
    ENTITY_MERGE = "entity_merge"
    ENTITY_SPLIT = "entity_split"
    PREDICATE = "predicate"
    PUBLISH = "publish"
    POLICY = "policy"


class EraseTargetKind(StrEnum):
    FACT = "fact"
    ENTITY = "entity"
    EPISODE = "episode"
    TEXT = "text"
    SCOPE = "scope"
