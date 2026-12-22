from __future__ import annotations

import itertools
from collections.abc import Hashable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from uuid import UUID

from agentmem_server.domain.enums import Cardinality, EndReason, FactStatus, OperationKind, Polarity

ObjectKey = Hashable

EARLIEST = datetime.min.replace(tzinfo=UTC)


@dataclass(frozen=True)
class ExistingFact:
    id: UUID
    object_key: ObjectKey
    trust: int
    confidence: float
    status: FactStatus
    valid_from: datetime | None
    valid_to: datetime | None
    inferred: bool = False
    end_reason: EndReason | None = None


@dataclass(frozen=True)
class Candidate:
    object_key: ObjectKey | None
    trust: int
    confidence: float
    valid_from: datetime | None
    observed_at: datetime
    polarity: Polarity = Polarity.ASSERT
    replaces_key: ObjectKey | None = None
    target_fact_id: UUID | None = None
    inferred: bool = False

    def outranks(self, fact: ExistingFact) -> bool:
        if self.inferred and not fact.inferred:
            return False
        return self.trust >= fact.trust


@dataclass(frozen=True)
class Reinforce:
    fact_id: UUID
    confidence: float


@dataclass(frozen=True)
class Insert:
    status: FactStatus
    valid_from: datetime | None
    valid_to: datetime | None
    from_observed_time: bool
    end_reason: EndReason | None = None


@dataclass(frozen=True)
class CloseVersion:
    fact_id: UUID
    valid_to: datetime
    reason: EndReason


@dataclass(frozen=True)
class Retract:
    fact_id: UUID


@dataclass(frozen=True)
class Contest:
    fact_id: UUID
    valid_to: datetime | None
    reason: EndReason | None


@dataclass(frozen=True)
class Reopen:
    fact_id: UUID
    valid_to: datetime | None
    reason: EndReason | None


Action = Reinforce | Insert | CloseVersion | Retract | Reopen | Contest


@dataclass(frozen=True)
class Decision:
    rule: OperationKind
    explanation: str
    actions: tuple[Action, ...] = field(default_factory=tuple)

    @property
    def is_noop(self) -> bool:
        return not self.actions


class ResolutionError(ValueError):
    pass


def combine_confidence(current: float, incoming: float) -> float:
    return 1.0 - (1.0 - current) * (1.0 - incoming)


def covers(fact: ExistingFact, instant: datetime) -> bool:
    starts_before = fact.valid_from is None or fact.valid_from <= instant
    ends_after = fact.valid_to is None or instant < fact.valid_to
    return starts_before and ends_after


def _matching_row(facts: Sequence[ExistingFact], key: ObjectKey, instant: datetime | None) -> ExistingFact | None:
    for fact in facts:
        if fact.object_key != key:
            continue
        if instant is None and fact.valid_to is None:
            return fact
        if instant is not None and covers(fact, instant):
            return fact
    return None


def _covering(facts: Sequence[ExistingFact], instant: datetime) -> ExistingFact | None:
    hits = [fact for fact in facts if covers(fact, instant)]
    if len(hits) > 1:
        raise ResolutionError("more than one asserted single-valued fact covers the same instant")
    return hits[0] if hits else None


def _starts_later(instant: datetime, fact: ExistingFact) -> bool:
    return fact.valid_from is None or instant > fact.valid_from


def _starts_open_after(fact: ExistingFact, instant: datetime) -> bool:
    return fact.valid_to is None and fact.valid_from is not None and fact.valid_from > instant


def _next_start(facts: Sequence[ExistingFact], instant: datetime) -> datetime | None:
    starts = [fact.valid_from for fact in facts if fact.valid_from is not None and fact.valid_from > instant]
    return min(starts) if starts else None


def _reinforce(fact: ExistingFact, candidate: Candidate, rule: OperationKind, explanation: str) -> Decision:
    return Decision(
        rule=rule,
        explanation=explanation,
        actions=(Reinforce(fact.id, combine_confidence(fact.confidence, candidate.confidence)),),
    )


def resolve(candidate: Candidate, cardinality: Cardinality, current: Sequence[ExistingFact]) -> Decision:
    kept = [fact for fact in current if fact.status is not FactStatus.RETRACTED]
    endings = [fact for fact in kept if fact.status is FactStatus.ENDED]
    live = [fact for fact in kept if fact.status is not FactStatus.ENDED]
    if candidate.target_fact_id is not None:
        return _resolve_explicit_correction(candidate, cardinality, kept)
    if candidate.polarity is Polarity.NEGATE:
        return _resolve_negation(candidate, cardinality, live, endings)
    if candidate.object_key is None:
        raise ResolutionError("an asserted claim needs an object")
    if candidate.replaces_key is not None:
        corrected = _resolve_value_correction(candidate, cardinality, live)
        if corrected is not None:
            return corrected
    if any(ending.object_key == candidate.object_key for ending in endings) and candidate.valid_from is None:
        candidate = replace(candidate, valid_from=candidate.observed_at)
    if candidate.valid_from is None and _only_later(candidate, live):
        candidate = replace(candidate, valid_from=candidate.observed_at)
    decision = _resolve_many(candidate, live) if cardinality is Cardinality.MANY else _resolve_one(candidate, live)
    return _bounded_by_endings(decision, candidate.object_key, endings)


def _only_later(candidate: Candidate, live: Sequence[ExistingFact]) -> bool:
    same = [fact for fact in live if fact.object_key == candidate.object_key]
    if not same or any(covers(fact, candidate.observed_at) for fact in same):
        return False
    return all(fact.valid_from is not None and fact.valid_from > candidate.observed_at for fact in same)


def _bounded_by_endings(decision: Decision, key: ObjectKey, endings: Sequence[ExistingFact]) -> Decision:
    stops = [ending.valid_from for ending in endings if ending.object_key == key and ending.valid_from is not None]
    if not stops:
        return decision
    actions: list[Action] = []
    bounded = False
    for action in decision.actions:
        if isinstance(action, Insert) and action.status is FactStatus.ASSERTED and action.valid_from is not None:
            start = action.valid_from
            later = [stop for stop in stops if stop > start and (action.valid_to is None or stop < action.valid_to)]
            if later:
                actions.append(replace(action, valid_to=min(later), end_reason=EndReason.NEGATED))
                bounded = True
                continue
        actions.append(action)
    if not bounded:
        return decision
    return Decision(
        rule=decision.rule,
        explanation=decision.explanation + "; it ends where a stored statement says it stopped being true",
        actions=tuple(actions),
    )


def _resolve_many(candidate: Candidate, live: Sequence[ExistingFact]) -> Decision:
    asserted = [fact for fact in live if fact.status is FactStatus.ASSERTED]
    same = _matching_row(asserted, candidate.object_key, candidate.valid_from)
    if same is not None and candidate.valid_from is not None and _starts_later(candidate.valid_from, same):
        return _restate(same, candidate.valid_from)
    if same is not None:
        return _reinforce(same, candidate, OperationKind.REINFORCE, "the same value is already current")
    if candidate.valid_from is not None:
        start = candidate.valid_from
        later = [
            fact.valid_from
            for fact in asserted
            if fact.object_key == candidate.object_key and fact.valid_from is not None and fact.valid_from > start
        ]
        if later:
            return Decision(
                rule=OperationKind.BACKFILL,
                explanation="the same value is already stored from a later date, so this period ends where it starts",
                actions=(
                    Insert(
                        FactStatus.ASSERTED, start, min(later), from_observed_time=False, end_reason=EndReason.RESTATED
                    ),
                ),
            )
    return Decision(
        rule=OperationKind.ADD,
        explanation="many-valued predicate: the new value is stored alongside the others",
        actions=(Insert(FactStatus.ASSERTED, candidate.valid_from, None, from_observed_time=False),),
    )


def _restate(same: ExistingFact, start: datetime) -> Decision:
    return Decision(
        rule=OperationKind.RESTATE,
        explanation="the same value was stated again from a later date, so that date starts its own period",
        actions=(
            CloseVersion(same.id, start, EndReason.RESTATED),
            Insert(FactStatus.ASSERTED, start, same.valid_to, from_observed_time=False, end_reason=same.end_reason),
        ),
    )


def _resolve_one(candidate: Candidate, live: Sequence[ExistingFact]) -> Decision:
    asserted = [fact for fact in live if fact.status is FactStatus.ASSERTED]
    contested = [fact for fact in live if fact.status is FactStatus.CONTESTED]
    same = _matching_row(asserted, candidate.object_key, candidate.valid_from)
    if same is not None and candidate.valid_from is not None and _starts_later(candidate.valid_from, same):
        return _restate(same, candidate.valid_from)
    if same is not None:
        return _reinforce(same, candidate, OperationKind.REINFORCE, "the same value is already current")
    if not asserted:
        return Decision(
            rule=OperationKind.ADD,
            explanation="no current value for this single-valued predicate",
            actions=(Insert(FactStatus.ASSERTED, candidate.valid_from, None, from_observed_time=False),),
        )
    instant = candidate.valid_from
    from_observed = instant is None
    if instant is None:
        instant = candidate.observed_at
    covering = _covering(asserted, instant)
    if covering is None:
        end, reason, demoted = _until_stronger(candidate, asserted, instant)
        if end is None and not demoted:
            return Decision(
                rule=OperationKind.ADD,
                explanation="every earlier value had already ended before this one starts",
                actions=(Insert(FactStatus.ASSERTED, instant, None, from_observed_time=from_observed),),
            )
        return Decision(
            rule=OperationKind.BACKFILL,
            explanation=_with_demotions(
                "the value is dated before the current one, so it is stored as history", demoted
            ),
            actions=(
                *demoted,
                Insert(FactStatus.ASSERTED, instant, end, from_observed_time=from_observed, end_reason=reason),
            ),
        )
    if covering.valid_from is not None and covering.valid_from == instant:
        if candidate.outranks(covering) and candidate.trust > covering.trust:
            end, reason, demoted = _until_stronger(candidate, asserted, instant)
            return Decision(
                rule=OperationKind.OVERRIDE,
                explanation=_with_demotions(
                    "a more trusted source gives a different value for the same period", demoted
                ),
                actions=(
                    Retract(covering.id),
                    *demoted,
                    Insert(FactStatus.ASSERTED, instant, end, from_observed_time=from_observed, end_reason=reason),
                ),
            )
        return _hold(
            candidate,
            contested,
            instant,
            covering.valid_to,
            from_observed,
            "another source of equal or higher trust gives a different value from the same start time, "
            "so this one is kept as contested",
        )
    if not candidate.outranks(covering):
        return _hold(
            candidate,
            contested,
            instant,
            covering.valid_to,
            from_observed,
            "a less trusted source disagrees with the current value, so it is kept as contested",
        )
    rule = OperationKind.SUPERSEDE if covering.valid_to is None else OperationKind.BACKFILL
    explanation = (
        "single-valued predicate: the new value replaces the current one from its start time"
        if covering.valid_to is None
        else "the value changed inside an already closed period, so that period is split"
    )
    end, reason, demoted = _until_stronger(candidate, asserted, instant)
    return Decision(
        rule=rule,
        explanation=_with_demotions(explanation, demoted),
        actions=(
            CloseVersion(covering.id, instant, EndReason.SUPERSEDED),
            *demoted,
            Insert(FactStatus.ASSERTED, instant, end, from_observed_time=from_observed, end_reason=reason),
        ),
    )


def _stands_against(fact: ExistingFact, trust: int, inferred: bool) -> bool:
    if inferred and not fact.inferred:
        return True
    if fact.inferred and not inferred:
        return False
    return fact.trust >= trust


def _until_stronger(
    candidate: Candidate, asserted: Sequence[ExistingFact], instant: datetime
) -> tuple[datetime | None, EndReason | None, tuple[Contest, ...]]:
    return _until_standing(candidate.trust, candidate.inferred, asserted, instant)


def _until_standing(
    trust: int, inferred: bool, asserted: Sequence[ExistingFact], instant: datetime
) -> tuple[datetime | None, EndReason | None, tuple[Contest, ...]]:
    later = sorted(
        (fact for fact in asserted if fact.valid_from is not None and fact.valid_from > instant),
        key=lambda fact: (fact.valid_from, str(fact.id)),
    )
    demoted: list[Contest] = []
    for fact in later:
        if _stands_against(fact, trust, inferred):
            return fact.valid_from, EndReason.SUPERSEDED, tuple(demoted)
        demoted.append(Contest(fact.id, fact.valid_to, fact.end_reason))
    return None, None, tuple(demoted)


def _with_demotions(explanation: str, demoted: Sequence[Contest]) -> str:
    if not demoted:
        return explanation
    return explanation + "; later values from less trusted sources are kept as contested"


def _hold(
    candidate: Candidate,
    contested: Sequence[ExistingFact],
    instant: datetime,
    valid_to: datetime | None,
    from_observed: bool,
    explanation: str,
) -> Decision:
    already = _matching_row(contested, candidate.object_key, instant)
    if already is not None:
        return _reinforce(
            already, candidate, OperationKind.REINFORCE_CONTESTED, "the same contested value was seen again"
        )
    return Decision(
        rule=OperationKind.HOLD,
        explanation=explanation,
        actions=(Insert(FactStatus.CONTESTED, instant, valid_to, from_observed_time=from_observed),),
    )


def _resolve_negation(
    candidate: Candidate, cardinality: Cardinality, live: Sequence[ExistingFact], endings: Sequence[ExistingFact]
) -> Decision:
    instant = candidate.valid_from if candidate.valid_from is not None else candidate.observed_at
    record: tuple[Action, ...] = ()
    if candidate.object_key is not None:
        known = next(
            (
                ending
                for ending in endings
                if ending.object_key == candidate.object_key and ending.valid_from == instant
            ),
            None,
        )
        record = (
            (Reinforce(known.id, combine_confidence(known.confidence, candidate.confidence)),)
            if known is not None
            else (Insert(FactStatus.ENDED, instant, None, from_observed_time=candidate.valid_from is None),)
        )
    asserted = [fact for fact in live if fact.status is FactStatus.ASSERTED]
    targets = [
        fact
        for fact in asserted
        if (covers(fact, instant) or (candidate.valid_from is None and _starts_open_after(fact, instant)))
        and (candidate.object_key is None or fact.object_key == candidate.object_key)
    ]
    if cardinality is Cardinality.ONE and candidate.object_key is None:
        targets = targets[:1]
    if not targets:
        return Decision(
            rule=OperationKind.NEGATE_UNMATCHED,
            explanation="nothing current matches the negated claim; the ending is kept for values that arrive later",
            actions=record,
        )
    allowed = [fact for fact in targets if candidate.outranks(fact)]
    if not allowed:
        return Decision(
            rule=OperationKind.NEGATE_HELD,
            explanation="the negation comes from a less trusted source than the current value",
        )
    actions: list[Action] = []
    for fact in allowed:
        if fact.valid_from is not None and fact.valid_from >= instant:
            actions.append(Retract(fact.id))
        else:
            actions.append(CloseVersion(fact.id, instant, EndReason.NEGATED))
    return Decision(
        rule=OperationKind.CLOSE, explanation="the claim stopped being true", actions=(*tuple(actions), *record)
    )


def _resolve_value_correction(
    candidate: Candidate, cardinality: Cardinality, live: Sequence[ExistingFact]
) -> Decision | None:
    asserted = [fact for fact in live if fact.status is FactStatus.ASSERTED]
    wrong = [fact for fact in asserted if fact.object_key == candidate.replaces_key]
    if cardinality is Cardinality.ONE:
        instant = candidate.valid_from
        if instant is not None:
            wrong = [fact for fact in wrong if covers(fact, instant)]
        else:
            wrong = [fact for fact in wrong if fact.valid_to is None] or wrong
    if not wrong:
        return None
    target = max(wrong, key=lambda fact: (fact.valid_from is not None, fact.valid_from or candidate.observed_at))
    if not candidate.outranks(target):
        return None
    return _correction_actions(candidate, target, cardinality, asserted)


def _resolve_explicit_correction(
    candidate: Candidate, cardinality: Cardinality, live: Sequence[ExistingFact]
) -> Decision:
    target = next((fact for fact in live if fact.id == candidate.target_fact_id), None)
    if target is None:
        raise ResolutionError("the fact to correct is not a current belief")
    if candidate.object_key is None:
        reopened = _reopened_by_retraction(target, cardinality, live)
        explanation = "the fact was never true"
        if reopened:
            explanation += "; the value it had cut short holds again"
        return Decision(rule=OperationKind.RETRACT, explanation=explanation, actions=(Retract(target.id), *reopened))
    if target.status is FactStatus.ENDED:
        raise ResolutionError("a statement that something stopped being true can be retracted but not given a value")
    asserted = [fact for fact in live if fact.status is FactStatus.ASSERTED]
    return _correction_actions(candidate, target, cardinality, asserted)


def _reopened_by_retraction(
    target: ExistingFact, cardinality: Cardinality, kept: Sequence[ExistingFact]
) -> tuple[Action, ...]:
    if target.valid_from is None and (target.status is not FactStatus.ASSERTED or cardinality is not Cardinality.ONE):
        return ()
    others = [fact for fact in kept if fact.id != target.id]
    asserted = [fact for fact in others if fact.status is FactStatus.ASSERTED]
    endings = [fact for fact in others if fact.status is FactStatus.ENDED]
    if target.status is FactStatus.ENDED:
        if cardinality is Cardinality.ONE:
            rivals, reason = list(asserted), EndReason.SUPERSEDED
        else:
            rivals = [fact for fact in asserted if fact.object_key == target.object_key]
            reason = EndReason.RESTATED
        return tuple(
            _reopen(fact, rivals, endings, reason)
            for fact in asserted
            if fact.valid_to == target.valid_from
            and fact.end_reason is EndReason.NEGATED
            and fact.object_key == target.object_key
        )
    if target.status is FactStatus.ASSERTED and cardinality is Cardinality.MANY:
        same = [fact for fact in asserted if fact.object_key == target.object_key]
        return tuple(
            _reopen(fact, same, endings, EndReason.RESTATED)
            for fact in same
            if fact.valid_to == target.valid_from and fact.end_reason is EndReason.RESTATED
        )
    if target.status is not FactStatus.ASSERTED or cardinality is not Cardinality.ONE:
        return ()
    return _refill(target, asserted, [fact for fact in others if fact.status is FactStatus.CONTESTED], endings)


def _refill(
    target: ExistingFact,
    asserted: Sequence[ExistingFact],
    contested: Sequence[ExistingFact],
    endings: Sequence[ExistingFact],
) -> tuple[Action, ...]:
    start = target.valid_from
    floor = start if start is not None else EARLIEST
    before = (
        next(
            (
                fact
                for fact in asserted
                if fact.valid_to == start and fact.end_reason in {EndReason.SUPERSEDED, EndReason.RESTATED}
            ),
            None,
        )
        if start is not None
        else None
    )
    held = sorted(
        (
            fact
            for fact in contested
            if (fact.valid_from is not None and fact.valid_from >= start if start is not None else True)
            and (target.valid_to is None or fact.valid_from is None or fact.valid_from < target.valid_to)
        ),
        key=lambda fact: (fact.valid_from or EARLIEST, -fact.trust, str(fact.id)),
    )
    chain: list[ExistingFact] = [before] if before is not None else []
    for fact in held:
        if not chain or _takes_over(fact, chain[-1]):
            chain.append(fact)
    if not chain:
        return ()
    actions: list[Action] = []
    for current, following in itertools.pairwise(chain):
        actions.append(Reopen(current.id, following.valid_from, EndReason.SUPERSEDED))
    last = chain[-1]
    anchor = last.valid_from or floor
    taken = {fact.id for fact in chain}
    rivals = [fact for fact in asserted if fact.id not in taken]
    end, reason, demoted = _until_standing(last.trust, last.inferred, rivals, anchor)
    stops = [
        ending.valid_from
        for ending in endings
        if ending.object_key == last.object_key
        and ending.valid_from is not None
        and ending.valid_from > anchor
        and (end is None or ending.valid_from < end)
    ]
    if stops:
        end, reason = min(stops), EndReason.NEGATED
        demoted = tuple(contest for contest in demoted if _starts_before(contest, asserted, end))
    actions.append(Reopen(last.id, end, reason))
    return (*demoted, *actions)


def _starts_before(contest: Contest, asserted: Sequence[ExistingFact], end: datetime) -> bool:
    fact = next(fact for fact in asserted if fact.id == contest.fact_id)
    return fact.valid_from is not None and fact.valid_from < end


def _takes_over(fact: ExistingFact, holder: ExistingFact) -> bool:
    if holder.inferred and not fact.inferred:
        return True
    if fact.inferred and not holder.inferred:
        return False
    if fact.valid_from == holder.valid_from:
        return fact.trust > holder.trust
    return fact.trust >= holder.trust


def _reopen(
    fact: ExistingFact,
    rivals: Sequence[ExistingFact],
    endings: Sequence[ExistingFact],
    rival_reason: EndReason = EndReason.SUPERSEDED,
) -> Reopen:
    def after(instant: datetime | None) -> bool:
        return instant is not None and (fact.valid_from is None or instant > fact.valid_from)

    limits = [(rival.valid_from, rival_reason) for rival in rivals if rival.id != fact.id]
    limits += [(ending.valid_from, EndReason.NEGATED) for ending in endings if ending.object_key == fact.object_key]
    bounded = [(instant, reason) for instant, reason in limits if instant is not None and after(instant)]
    if not bounded:
        return Reopen(fact.id, None, None)
    end, reason = min(bounded, key=lambda limit: limit[0])
    return Reopen(fact.id, end, reason)


def _end_reason(target: ExistingFact, end: datetime | None) -> EndReason | None:
    if end is None:
        return None
    return target.end_reason if end == target.valid_to else EndReason.SUPERSEDED


def _correction_actions(
    candidate: Candidate, target: ExistingFact, cardinality: Cardinality, asserted: Sequence[ExistingFact]
) -> Decision:
    start = candidate.valid_from if candidate.valid_from is not None else target.valid_from
    end = target.valid_to
    if start is not None and end is not None and start >= end:
        raise ResolutionError("the corrected value would start after the fact it corrects had already ended")
    others = [fact for fact in asserted if fact.id != target.id]
    if cardinality is Cardinality.ONE and others:
        if start is not None:
            blocking = _covering(others, start)
            if blocking is not None:
                raise ResolutionError("the corrected value would overlap another current value")
            next_start = _next_start(others, start)
            if next_start is not None and (end is None or next_start < end):
                end = next_start
        elif any(fact.valid_from is None or (end is not None and fact.valid_from < end) for fact in others):
            raise ResolutionError("the corrected value has no start time and would overlap another value")
    same = next(
        (
            fact
            for fact in others
            if fact.object_key == candidate.object_key and fact.valid_from == start and fact.valid_to == end
        ),
        None,
    )
    if same is not None:
        return Decision(
            rule=OperationKind.CORRECT,
            explanation="the wrong fact was retracted and the right value was already stored",
            actions=(
                Retract(target.id),
                Reinforce(same.id, combine_confidence(same.confidence, candidate.confidence)),
            ),
        )
    return Decision(
        rule=OperationKind.CORRECT,
        explanation="the wrong fact was retracted and replaced for the same period",
        actions=(
            Retract(target.id),
            Insert(FactStatus.ASSERTED, start, end, from_observed_time=False, end_reason=_end_reason(target, end)),
        ),
    )
