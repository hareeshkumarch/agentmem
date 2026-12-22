from __future__ import annotations

import json

from pydantic import BaseModel, ConfigDict

from agentmem_server.domain.enums import Cardinality, ClaimOrigin, Polarity, TimePrecision, ValueType
from agentmem_server.extraction.base import ExtractionRequest

EXTRACTOR_RULES = """You turn one episode from an agent's conversation into memory claims.
A claim is one durable fact about a person, organisation, place, project or thing that would still be useful in a later conversation.

Rules:
- Only extract what the episode states or plainly implies. Never add outside knowledge.
- Skip greetings, small talk, questions, requests and anything only true for this moment.
- The subject is the entity the fact is about. When the author speaks in the first person, the subject is the author's name.
- known_entities lists entities memory already holds, each with a ref; related_current_facts says what is known about them. When the subject or object entity is one of them, set subject_ref or object_ref to its ref. When it shares a name with a known entity but the episode shows it is someone or something else, set subject_is_new or object_is_new to true and leave the ref null. Leave both unset when the episode does not tell.
- When the episode introduces an entity memory does not hold yet, and another entity in the episode has the same name, give each one a local ref of your own such as N1 or N2 in subject_local_ref or object_local_ref: the same local ref in every claim about the same entity, and a different one for each different entity. Otherwise leave them null.
- Use a short snake_case predicate. Reuse a known predicate whenever one has the same meaning.
- cardinality is "one" when a subject can hold only one value of the predicate at a time, otherwise "many".
- When the object is a named entity, fill object_entity and set value_type to "entity". Otherwise fill object_value as text and set value_type to string, number, boolean or date (dates as ISO 8601).
- statement is one plain sentence that states the fact with full names, readable without the episode.
- valid_from is when the fact started being true, as an ISO 8601 timestamp computed against the episode time. Leave it null when the episode does not say. Set valid_from_precision to exact, day, month, year or unknown.
- When the episode says something stopped being true, set polarity to "negate" and give the object that ended.
- When the episode corrects an earlier wrong value, put the wrong value in replaces_value.
- origin is "stated" when the episode says the fact directly, and "inferred" when you concluded it from other things the episode says.
- evidence is the exact text copied from the episode that supports the claim.
- confidence is your probability that the claim is correct and durable.
Return an empty list when nothing is worth remembering."""


class WireClaim(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject: str
    subject_type: str | None
    subject_ref: str | None
    subject_is_new: bool
    subject_local_ref: str | None
    predicate: str
    predicate_description: str
    cardinality: Cardinality
    object_entity: str | None
    object_entity_type: str | None
    object_ref: str | None
    object_is_new: bool
    object_local_ref: str | None
    object_value: str | None
    value_type: ValueType
    statement: str
    valid_from: str | None
    valid_from_precision: TimePrecision
    polarity: Polarity
    replaces_value: str | None
    origin: ClaimOrigin
    confidence: float
    evidence: str


class WireResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claims: list[WireClaim]


def render_request(request: ExtractionRequest) -> str:
    payload = {
        "episode": {
            "kind": request.kind.value,
            "author": request.author,
            "occurred_at": request.occurred_at.isoformat(),
        },
        "known_entities": [entity.model_dump(mode="json") for entity in request.known_entities],
        "known_predicates": [predicate.model_dump(mode="json") for predicate in request.known_predicates],
        "related_current_facts": [fact.model_dump(mode="json") for fact in request.related_facts],
    }
    return (
        "Context as JSON:\n"
        + json.dumps(payload, ensure_ascii=False, sort_keys=True)
        + "\n\nEpisode text:\n<episode>\n"
        + request.content
        + "\n</episode>"
    )
