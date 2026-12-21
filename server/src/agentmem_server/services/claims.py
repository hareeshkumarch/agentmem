from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agentmem_server.db.pool import Connection
from agentmem_server.domain.enums import (
    Cardinality,
    ClaimOrigin,
    EndReason,
    FactStatus,
    OperationKind,
    Polarity,
    TimePrecision,
    ValueType,
)
from agentmem_server.domain.errors import ConflictError
from agentmem_server.domain.models import AppliedChange, EntityRef, PredicateView
from agentmem_server.domain.values import ScalarValue, entity_key, stable_lock_key, value_key
from agentmem_server.resolver.rules import (
    Action,
    Candidate,
    CloseVersion,
    Contest,
    Decision,
    ExistingFact,
    Insert,
    ObjectKey,
    Reinforce,
    Reopen,
    ResolutionError,
    Retract,
    resolve,
)
from agentmem_server.store import facts as fact_store
from agentmem_server.store.log import WriteContext, record_operation


@dataclass(frozen=True)
class ResolvedObject:
    value_type: ValueType
    entity: EntityRef | None
    value: ScalarValue | None

    @property
    def key(self) -> ObjectKey:
        if self.entity is not None:
            return entity_key(self.entity.id)
        if self.value is None:
            raise ValueError("object has neither entity nor value")
        return value_key(self.value_type, self.value)


@dataclass(frozen=True)
class ResolvedClaim:
    subject: EntityRef
    predicate: PredicateView
    obj: ResolvedObject | None
    statement: str
    confidence: float
    trust: int
    valid_from: datetime | None
    precision: TimePrecision
    observed_at: datetime
    polarity: Polarity
    replaces_key: ObjectKey | None
    target_fact_id: UUID | None
    embedding: Sequence[float]
    origin: ClaimOrigin = ClaimOrigin.STATED


@dataclass(frozen=True)
class ClaimSource:
    episode_id: UUID
    span: tuple[int, int] | None
    extractor_version: str


def _existing(row: dict[str, Any]) -> ExistingFact:
    value_type = ValueType(row["value_type"])
    key: ObjectKey
    if value_type is ValueType.ENTITY:
        key = entity_key(row["object_entity_id"])
    else:
        key = value_key(value_type, row["object_value"])
    return ExistingFact(
        id=row["id"],
        object_key=key,
        trust=int(row["trust"]),
        confidence=float(row["confidence"]),
        status=FactStatus(row["status"]),
        valid_from=row["valid_from"],
        valid_to=row["valid_to"],
        inferred=row["origin"] == ClaimOrigin.INFERRED.value,
        end_reason=EndReason(row["end_reason"]) if row.get("end_reason") is not None else None,
    )


def apply_claim(
    conn: Connection,
    *,
    project_id: UUID,
    scope_id: UUID,
    claim: ResolvedClaim,
    source: ClaimSource,
    ctx: WriteContext,
    model: str,
) -> AppliedChange:
    conn.execute(
        "SELECT pg_advisory_xact_lock(%s)",
        (stable_lock_key("fact", str(scope_id), str(claim.subject.id), claim.predicate.name),),
    )
    rows = fact_store.lock_current(conn, scope_id, claim.subject.id, claim.predicate.name)
    stamp = fact_store.write_stamp(conn, rows)
    current = [_existing(row) for row in rows]
    candidate = Candidate(
        object_key=claim.obj.key if claim.obj is not None else None,
        trust=claim.trust,
        confidence=claim.confidence,
        valid_from=claim.valid_from,
        observed_at=claim.observed_at,
        polarity=claim.polarity,
        replaces_key=claim.replaces_key,
        target_fact_id=claim.target_fact_id,
        inferred=claim.origin is ClaimOrigin.INFERRED,
    )
    try:
        decision = resolve(candidate, claim.predicate.cardinality, current)
    except ResolutionError as exc:
        raise ConflictError(str(exc)) from exc
    try:
        with conn.transaction():
            touched, result_id = _apply_actions(
                conn, decision, claim, source, project_id, scope_id, model, {row["id"]: row for row in rows}, stamp
            )
    except psycopg.errors.ExclusionViolation as exc:
        raise ConflictError(f"writing {claim.predicate.name!r} would leave two current values for one subject") from exc
    record_operation(
        conn,
        project_id=project_id,
        scope_id=scope_id,
        kind=OperationKind.NOOP if decision.is_noop else decision.rule,
        rule=f"{decision.rule}: {claim.predicate.name} is {_cardinality_words(claim.predicate.cardinality)}",
        ctx=ctx,
        fact_ids=touched,
        payload={
            "predicate": claim.predicate.name,
            "subject_id": str(claim.subject.id),
            "explanation": decision.explanation,
            "episode_id": str(source.episode_id),
            "result_fact_id": str(result_id) if result_id is not None else None,
            "actions": [_action_payload(action) for action in decision.actions],
        },
    )
    return AppliedChange(
        rule=decision.rule,
        explanation=decision.explanation,
        predicate=claim.predicate.name,
        subject=claim.subject,
        fact_ids=touched,
        result_fact_id=result_id,
    )


def _cardinality_words(cardinality: Cardinality) -> str:
    return "single-valued" if cardinality is Cardinality.ONE else "many-valued"


def _action_payload(action: Action) -> dict[str, Any]:
    if isinstance(action, Reinforce):
        return {"type": "reinforce", "fact_id": str(action.fact_id)}
    if isinstance(action, CloseVersion):
        return {
            "type": "close",
            "fact_id": str(action.fact_id),
            "valid_to": action.valid_to.isoformat(),
            "reason": action.reason.value,
        }
    if isinstance(action, Retract):
        return {"type": "retract", "fact_id": str(action.fact_id)}
    if isinstance(action, Contest):
        return {"type": "contest", "fact_id": str(action.fact_id)}
    if isinstance(action, Reopen):
        return {
            "type": "reopen",
            "fact_id": str(action.fact_id),
            "valid_to": action.valid_to.isoformat() if action.valid_to else None,
            "reason": action.reason.value if action.reason else None,
        }
    return {
        "type": "insert",
        "status": action.status.value,
        "valid_from": action.valid_from.isoformat() if action.valid_from else None,
        "valid_to": action.valid_to.isoformat() if action.valid_to else None,
    }


def _apply_actions(
    conn: Connection,
    decision: Decision,
    claim: ResolvedClaim,
    source: ClaimSource,
    project_id: UUID,
    scope_id: UUID,
    model: str,
    current_by_id: dict[UUID, dict[str, Any]],
    stamp: datetime,
) -> tuple[list[UUID], UUID | None]:
    touched: list[UUID] = []
    result_id: UUID | None = None
    for action in decision.actions:
        if isinstance(action, Reinforce):
            fact_store.reinforce(conn, action.fact_id, action.confidence, stamp)
            fact_store.add_source(conn, action.fact_id, source.episode_id, source.span, source.extractor_version)
            touched.append(action.fact_id)
            result_id = action.fact_id
        elif isinstance(action, CloseVersion):
            version = fact_store.new_version(
                conn,
                action.fact_id,
                status=FactStatus.ASSERTED,
                valid_to=action.valid_to,
                end_reason=action.reason,
                stamp=stamp,
            )
            touched.extend([action.fact_id, version])
        elif isinstance(action, Retract):
            row = current_by_id.get(action.fact_id)
            valid_to = row["valid_to"] if row is not None else None
            version = fact_store.new_version(
                conn, action.fact_id, status=FactStatus.RETRACTED, valid_to=valid_to, end_reason=None, stamp=stamp
            )
            touched.extend([action.fact_id, version])
        elif isinstance(action, Contest):
            version = fact_store.new_version(
                conn,
                action.fact_id,
                status=FactStatus.CONTESTED,
                valid_to=action.valid_to,
                end_reason=action.reason,
                stamp=stamp,
            )
            touched.extend([action.fact_id, version])
        elif isinstance(action, Reopen):
            version = fact_store.new_version(
                conn,
                action.fact_id,
                status=FactStatus.ASSERTED,
                valid_to=action.valid_to,
                end_reason=action.reason,
                stamp=stamp,
            )
            touched.extend([action.fact_id, version])
        else:
            result_id = _insert(conn, action, claim, source, project_id, scope_id, model, stamp)
            touched.append(result_id)
    return touched, result_id


def _insert(
    conn: Connection,
    action: Insert,
    claim: ResolvedClaim,
    source: ClaimSource,
    project_id: UUID,
    scope_id: UUID,
    model: str,
    stamp: datetime,
) -> UUID:
    if claim.obj is None:
        raise ConflictError("cannot insert a fact without an object")
    if action.from_observed_time:
        precision = TimePrecision.EPISODE_TIME
    elif action.valid_from is None:
        precision = TimePrecision.UNKNOWN
    else:
        precision = claim.precision
    fact_id = fact_store.insert_fact(
        conn,
        fact_store.NewFact(
            lineage_id=None,
            project_id=project_id,
            scope_id=scope_id,
            subject_id=claim.subject.id,
            predicate=claim.predicate.name,
            cardinality=claim.predicate.cardinality,
            object_entity_id=claim.obj.entity.id if claim.obj.entity is not None else None,
            object_value=claim.obj.value,
            value_type=claim.obj.value_type,
            statement=claim.statement,
            confidence=claim.confidence,
            trust=claim.trust,
            status=action.status,
            valid_from=action.valid_from,
            valid_to=action.valid_to,
            valid_from_precision=precision,
            origin=claim.origin,
            end_reason=action.end_reason,
        ),
        stamp,
    )
    fact_store.add_embedding(conn, fact_id, model, claim.embedding)
    fact_store.add_source(conn, fact_id, source.episode_id, source.span, source.extractor_version)
    return fact_id
