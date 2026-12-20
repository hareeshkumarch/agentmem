from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from agentmem_server.domain.enums import Cardinality, EndReason, FactStatus, Polarity
from agentmem_server.resolver.rules import (
    Candidate,
    CloseVersion,
    Contest,
    ExistingFact,
    Insert,
    Reinforce,
    Reopen,
    ResolutionError,
    Retract,
    combine_confidence,
    resolve,
)

T0 = datetime(2025, 1, 1, tzinfo=UTC)
T1 = datetime(2026, 1, 1, tzinfo=UTC)
T2 = datetime(2026, 6, 1, tzinfo=UTC)
NOW = datetime(2026, 12, 19, tzinfo=UTC)


def fact(
    key: str,
    *,
    start: datetime | None,
    end: datetime | None = None,
    trust: int = 3,
    status: FactStatus = FactStatus.ASSERTED,
) -> ExistingFact:
    return ExistingFact(uuid4(), key, trust, 0.8, status, start, end)


def cand(key: str | None, *, start: datetime | None = None, trust: int = 3, **extra: object) -> Candidate:
    return Candidate(key, trust, 0.6, start, NOW, **extra)  # type: ignore[arg-type]


def test_add_when_nothing_is_current() -> None:
    decision = resolve(cand("pune"), Cardinality.ONE, [])
    assert decision.rule == "add"
    assert decision.actions == (Insert(FactStatus.ASSERTED, None, None, from_observed_time=False),)


def test_reinforce_same_value() -> None:
    current = fact("pune", start=None)
    decision = resolve(cand("pune"), Cardinality.ONE, [current])
    assert decision.rule == "reinforce"
    assert decision.actions == (Reinforce(current.id, combine_confidence(0.8, 0.6)),)


def test_supersede_with_stated_time() -> None:
    current = fact("pune", start=T0)
    decision = resolve(cand("hyd", start=T2), Cardinality.ONE, [current])
    assert decision.rule == "supersede"
    assert decision.actions == (
        CloseVersion(current.id, T2, EndReason.SUPERSEDED),
        Insert(FactStatus.ASSERTED, T2, None, from_observed_time=False),
    )


def test_supersede_without_time_uses_observed_time() -> None:
    current = fact("pune", start=None)
    decision = resolve(cand("hyd"), Cardinality.ONE, [current])
    assert decision.rule == "supersede"
    assert decision.actions[1] == Insert(FactStatus.ASSERTED, NOW, None, from_observed_time=True)


def test_backfill_before_current_value() -> None:
    current = fact("hyd", start=T2)
    decision = resolve(cand("pune", start=T0), Cardinality.ONE, [current])
    assert decision.rule == "backfill"
    assert decision.actions == (
        Insert(FactStatus.ASSERTED, T0, T2, from_observed_time=False, end_reason=EndReason.SUPERSEDED),
    )


def test_backfill_splits_closed_period() -> None:
    old = fact("chennai", start=T0, end=T2)
    current = fact("hyd", start=T2)
    decision = resolve(cand("pune", start=T1), Cardinality.ONE, [old, current])
    assert decision.rule == "backfill"
    assert decision.actions == (
        CloseVersion(old.id, T1, EndReason.SUPERSEDED),
        Insert(FactStatus.ASSERTED, T1, T2, from_observed_time=False, end_reason=EndReason.SUPERSEDED),
    )


def test_an_earlier_trusted_value_keeps_later_less_trusted_values_contested() -> None:
    guess = fact("hyd", start=T1, trust=1)
    stated = fact("chennai", start=T2, trust=3)
    decision = resolve(cand("pune", start=T0, trust=3), Cardinality.ONE, [guess, stated])
    assert decision.rule == "backfill"
    assert decision.actions == (
        Contest(guess.id, None, None),
        Insert(FactStatus.ASSERTED, T0, T2, from_observed_time=False, end_reason=EndReason.SUPERSEDED),
    )


def test_a_later_value_of_equal_trust_still_takes_over() -> None:
    later = fact("hyd", start=T2, trust=3)
    decision = resolve(cand("pune", start=T0, trust=3), Cardinality.ONE, [later])
    assert decision.actions == (
        Insert(FactStatus.ASSERTED, T0, T2, from_observed_time=False, end_reason=EndReason.SUPERSEDED),
    )


def test_a_stated_value_is_not_contested_by_an_earlier_inferred_one() -> None:
    stated = fact("hyd", start=T2, trust=1)
    decision = resolve(cand("pune", start=T0, trust=4, inferred=True), Cardinality.ONE, [stated])
    assert decision.actions == (
        Insert(FactStatus.ASSERTED, T0, T2, from_observed_time=False, end_reason=EndReason.SUPERSEDED),
    )


def test_many_valued_restatement_keeps_its_later_date() -> None:
    held = fact("chess", start=T0)
    decision = resolve(cand("chess", start=T1), Cardinality.MANY, [held])
    assert decision.rule == "restate"
    assert decision.actions == (
        CloseVersion(held.id, T1, EndReason.RESTATED),
        Insert(FactStatus.ASSERTED, T1, None, from_observed_time=False),
    )


def test_many_valued_earlier_date_for_a_stored_value_ends_where_it_starts() -> None:
    held = fact("chess", start=T1)
    decision = resolve(cand("chess", start=T0), Cardinality.MANY, [held])
    assert decision.rule == "backfill"
    assert decision.actions == (
        Insert(FactStatus.ASSERTED, T0, T1, from_observed_time=False, end_reason=EndReason.RESTATED),
    )


def test_hold_when_less_trusted() -> None:
    current = fact("pune", start=T0, trust=3)
    decision = resolve(cand("hyd", start=T2, trust=1), Cardinality.ONE, [current])
    assert decision.rule == "hold"
    assert decision.actions == (Insert(FactStatus.CONTESTED, T2, None, from_observed_time=False),)


def test_contested_value_seen_again_is_reinforced() -> None:
    current = fact("pune", start=T0, trust=3)
    contested = fact("hyd", start=T2, trust=1, status=FactStatus.CONTESTED)
    decision = resolve(cand("hyd", start=T2, trust=1), Cardinality.ONE, [current, contested])
    assert decision.rule == "reinforce_contested"
    assert isinstance(decision.actions[0], Reinforce)
    assert decision.actions[0].fact_id == contested.id


def test_override_same_start_with_higher_trust() -> None:
    current = fact("pune", start=T1, trust=2)
    decision = resolve(cand("hyd", start=T1, trust=3), Cardinality.ONE, [current])
    assert decision.rule == "override"
    assert decision.actions == (Retract(current.id), Insert(FactStatus.ASSERTED, T1, None, from_observed_time=False))


def test_same_start_equal_trust_is_held() -> None:
    current = fact("pune", start=T1, trust=3)
    assert resolve(cand("hyd", start=T1, trust=3), Cardinality.ONE, [current]).rule == "hold"


def test_add_after_every_value_ended() -> None:
    ended = fact("pune", start=T0, end=T1)
    decision = resolve(cand("hyd", start=T2), Cardinality.ONE, [ended])
    assert decision.rule == "add"
    assert decision.actions == (Insert(FactStatus.ASSERTED, T2, None, from_observed_time=False),)


def test_negation_closes_matching_value() -> None:
    current = fact("acme", start=T0)
    decision = resolve(cand("acme", start=T2, polarity=Polarity.NEGATE), Cardinality.ONE, [current])
    assert decision.rule == "close"
    assert decision.actions == (
        CloseVersion(current.id, T2, EndReason.NEGATED),
        Insert(FactStatus.ENDED, T2, None, from_observed_time=False),
    )


def test_negation_of_other_value_changes_nothing() -> None:
    current = fact("acme", start=T0)
    decision = resolve(cand("globex", polarity=Polarity.NEGATE), Cardinality.ONE, [current])
    assert decision.rule == "negate_unmatched"
    assert [type(action) for action in decision.actions] == [Insert]
    assert decision.actions[0] == Insert(
        FactStatus.ENDED, decision.actions[0].valid_from, None, from_observed_time=True
    )


def test_negation_from_less_trusted_source_is_held() -> None:
    current = fact("acme", start=T0, trust=3)
    decision = resolve(cand("acme", trust=1, polarity=Polarity.NEGATE), Cardinality.ONE, [current])
    assert decision.rule == "negate_held"


def test_negation_at_start_retracts() -> None:
    current = fact("acme", start=T2)
    decision = resolve(cand("acme", start=T2, polarity=Polarity.NEGATE), Cardinality.ONE, [current])
    assert decision.actions == (Retract(current.id), Insert(FactStatus.ENDED, T2, None, from_observed_time=False))


def test_dated_negation_before_a_later_start_keeps_the_value() -> None:
    current = fact("acme", start=T2)
    decision = resolve(cand("acme", start=T1, polarity=Polarity.NEGATE), Cardinality.ONE, [current])
    assert decision.rule == "negate_unmatched"
    assert decision.actions == (Insert(FactStatus.ENDED, T1, None, from_observed_time=False),)


def test_undated_negation_of_a_planned_value_retracts_it() -> None:
    planned = fact("acme", start=datetime(2027, 3, 1, tzinfo=UTC))
    decision = resolve(cand("acme", polarity=Polarity.NEGATE), Cardinality.ONE, [planned])
    assert decision.actions == (Retract(planned.id), Insert(FactStatus.ENDED, NOW, None, from_observed_time=True))


def test_value_starting_after_a_stored_ending_is_open() -> None:
    ended = fact("acme", start=T1, status=FactStatus.ENDED)
    decision = resolve(cand("acme", start=T2), Cardinality.ONE, [ended])
    assert decision.actions == (Insert(FactStatus.ASSERTED, T2, None, from_observed_time=False),)


def test_value_starting_before_a_stored_ending_stops_there() -> None:
    ended = fact("acme", start=T2, status=FactStatus.ENDED)
    decision = resolve(cand("acme", start=T1), Cardinality.ONE, [ended])
    assert decision.actions == (
        Insert(FactStatus.ASSERTED, T1, T2, from_observed_time=False, end_reason=EndReason.NEGATED),
    )


def test_negation_without_object_closes_single_value() -> None:
    current = fact("acme", start=T0)
    decision = resolve(cand(None, polarity=Polarity.NEGATE), Cardinality.ONE, [current])
    assert decision.actions == (CloseVersion(current.id, NOW, EndReason.NEGATED),)


def test_many_valued_add_and_reinforce() -> None:
    existing = fact("python", start=None)
    assert resolve(cand("rust"), Cardinality.MANY, [existing]).rule == "add"
    assert resolve(cand("python"), Cardinality.MANY, [existing]).rule == "reinforce"


def test_many_valued_negation_closes_only_matching_value() -> None:
    python, rust = fact("python", start=T0), fact("rust", start=T0)
    decision = resolve(cand("rust", start=T2, polarity=Polarity.NEGATE), Cardinality.MANY, [python, rust])
    assert decision.actions == (
        CloseVersion(rust.id, T2, EndReason.NEGATED),
        Insert(FactStatus.ENDED, T2, None, from_observed_time=False),
    )


def test_value_correction_retracts_wrong_value() -> None:
    wrong = fact("pune", start=T0, trust=3)
    decision = resolve(cand("hyd", trust=4, replaces_key="pune"), Cardinality.ONE, [wrong])
    assert decision.rule == "correct"
    assert decision.actions == (Retract(wrong.id), Insert(FactStatus.ASSERTED, T0, None, from_observed_time=False))


def test_value_correction_without_match_falls_back_to_normal_rules() -> None:
    current = fact("pune", start=T0)
    assert resolve(cand("hyd", start=T2, replaces_key="delhi"), Cardinality.ONE, [current]).rule == "supersede"


def test_explicit_correction_keeps_period() -> None:
    target = fact("pune", start=T0, end=T2)
    later = fact("hyd", start=T2)
    decision = resolve(cand("chennai", target_fact_id=target.id), Cardinality.ONE, [target, later])
    assert decision.actions == (Retract(target.id), Insert(FactStatus.ASSERTED, T0, T2, from_observed_time=False))


def test_explicit_correction_clips_to_next_value() -> None:
    target = fact("pune", start=T0)
    later_contested = fact("hyd", start=T2, status=FactStatus.CONTESTED)
    decision = resolve(cand("chennai", start=T1, target_fact_id=target.id), Cardinality.ONE, [target, later_contested])
    assert decision.actions[1] == Insert(FactStatus.ASSERTED, T1, None, from_observed_time=False)


def test_explicit_correction_rejects_overlap() -> None:
    target = fact("pune", start=T1, end=T2)
    earlier = fact("delhi", start=T0, end=T1)
    with pytest.raises(ResolutionError):
        resolve(cand("chennai", start=T0, target_fact_id=target.id), Cardinality.ONE, [target, earlier])


def test_explicit_retraction() -> None:
    target = fact("pune", start=T0)
    decision = resolve(cand(None, target_fact_id=target.id), Cardinality.ONE, [target])
    assert decision.rule == "retract"
    assert decision.actions == (Retract(target.id),)


def replaced(key: str, *, start: datetime | None, end: datetime, reason: EndReason) -> ExistingFact:
    return replace(fact(key, start=start, end=end), end_reason=reason)


def test_retracting_a_replacement_reopens_the_value_it_cut_short() -> None:
    earlier = replaced("pune", start=T0, end=T1, reason=EndReason.SUPERSEDED)
    target = fact("hyd", start=T1)
    decision = resolve(cand(None, target_fact_id=target.id), Cardinality.ONE, [earlier, target])
    assert decision.actions == (Retract(target.id), Reopen(earlier.id, None, None))


def test_a_reopened_value_stops_at_the_next_value_or_its_own_ending() -> None:
    earlier = replaced("pune", start=T0, end=T1, reason=EndReason.SUPERSEDED)
    target = replaced("hyd", start=T1, end=T2, reason=EndReason.SUPERSEDED)
    later = fact("chennai", start=T2)
    decision = resolve(cand(None, target_fact_id=target.id), Cardinality.ONE, [earlier, target, later])
    assert decision.actions == (Retract(target.id), Reopen(earlier.id, T2, EndReason.SUPERSEDED))
    stop = fact("pune", start=NOW, status=FactStatus.ENDED)
    decision = resolve(cand(None, target_fact_id=target.id), Cardinality.ONE, [earlier, target, stop])
    assert decision.actions == (Retract(target.id), Reopen(earlier.id, NOW, EndReason.NEGATED))


def test_retracting_a_trusted_value_lets_the_values_it_held_back_take_over() -> None:
    stated = fact("pune", start=T0, trust=3)
    first = fact("hyd", start=T1, trust=1, status=FactStatus.CONTESTED)
    second = fact("chennai", start=T2, trust=2, status=FactStatus.CONTESTED)
    weaker = fact("delhi", start=NOW, trust=1, status=FactStatus.CONTESTED)
    decision = resolve(cand(None, target_fact_id=stated.id), Cardinality.ONE, [stated, first, second, weaker])
    assert decision.actions == (
        Retract(stated.id),
        Reopen(first.id, T2, EndReason.SUPERSEDED),
        Reopen(second.id, None, None),
    )


def test_retracting_an_ending_reopens_only_the_value_it_ended() -> None:
    ended = replaced("pune", start=T0, end=T1, reason=EndReason.NEGATED)
    other = replaced("hyd", start=None, end=T1, reason=EndReason.SUPERSEDED)
    stop = fact("pune", start=T1, status=FactStatus.ENDED)
    decision = resolve(cand(None, target_fact_id=stop.id), Cardinality.MANY, [ended, other, stop])
    assert decision.actions == (Retract(stop.id), Reopen(ended.id, None, None))


def test_retracting_a_value_does_not_reopen_one_that_ended_for_another_reason() -> None:
    expired = replaced("pune", start=T0, end=T1, reason=EndReason.EXPIRED)
    target = fact("hyd", start=T1)
    decision = resolve(cand(None, target_fact_id=target.id), Cardinality.ONE, [expired, target])
    assert decision.actions == (Retract(target.id),)


def test_correction_of_unknown_fact_fails() -> None:
    with pytest.raises(ResolutionError):
        resolve(cand("x", target_fact_id=uuid4()), Cardinality.ONE, [])


def test_overlapping_current_values_are_detected() -> None:
    first, second = fact("a", start=None), fact("b", start=T0)
    with pytest.raises(ResolutionError):
        resolve(cand("c", start=T1), Cardinality.ONE, [first, second])


def test_retracted_rows_are_ignored() -> None:
    gone = fact("pune", start=None, status=FactStatus.RETRACTED)
    assert resolve(cand("pune"), Cardinality.ONE, [gone]).rule == "add"


def test_assert_needs_object() -> None:
    with pytest.raises(ResolutionError):
        resolve(cand(None), Cardinality.ONE, [])


def test_inferred_claim_never_replaces_stated_value() -> None:
    stated = fact("pune", start=T0, trust=1)
    decision = resolve(cand("hyd", start=T2, trust=4, inferred=True), Cardinality.ONE, [stated])
    assert decision.rule == "hold"


def test_inferred_claim_cannot_close_stated_value() -> None:
    stated = fact("acme", start=T0, trust=1)
    decision = resolve(cand("acme", trust=4, inferred=True, polarity=Polarity.NEGATE), Cardinality.ONE, [stated])
    assert decision.rule == "negate_held"


def test_inferred_claim_can_replace_inferred_value() -> None:
    guessed = ExistingFact(uuid4(), "pune", 1, 0.5, FactStatus.ASSERTED, T0, None, inferred=True)
    assert resolve(cand("hyd", start=T2, trust=1, inferred=True), Cardinality.ONE, [guessed]).rule == "supersede"


def test_stated_claim_replaces_inferred_value() -> None:
    guessed = ExistingFact(uuid4(), "pune", 1, 0.5, FactStatus.ASSERTED, T0, None, inferred=True)
    assert resolve(cand("hyd", start=T2, trust=1), Cardinality.ONE, [guessed]).rule == "supersede"


def test_an_ending_cannot_be_corrected_to_a_value() -> None:
    ended = fact("acme", start=T1, status=FactStatus.ENDED)
    with pytest.raises(ResolutionError):
        resolve(cand("globex", target_fact_id=ended.id), Cardinality.ONE, [ended])
