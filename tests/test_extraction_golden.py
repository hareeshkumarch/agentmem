from __future__ import annotations

import pytest
from agentmem_server.services.runtime import Runtime

from benchmark.extraction import Case, LabelledExtractor, load_cases, replay, score_claims

CASES = load_cases()


def _labelled(runtime: Runtime, labels: LabelledExtractor) -> Runtime:
    return Runtime(
        db=runtime.db,
        settings=runtime.settings,
        embedder=runtime.embedder,
        extractor=labels,
        counter=runtime.counter,
        vector_indexes=runtime.vector_indexes,
    )


def test_the_golden_set_is_large_and_varied():
    episodes = sum(len(case.episodes) for case in CASES)
    categories = {case.category for case in CASES}
    assert len({case.id for case in CASES}) == len(CASES)
    assert episodes >= 120
    assert {"move", "job", "correction", "negation", "relative_date", "names", "trust", "noise"} <= categories
    for case in CASES:
        for episode in case.episodes:
            for claim in episode.claims:
                assert claim.p in case.predicates, (case.id, claim.p)


@pytest.mark.parametrize(
    "case",
    [
        pytest.param(case, id=case.id, marks=[pytest.mark.xfail(strict=True, reason=case.limitation)])
        if case.limitation
        else pytest.param(case, id=case.id)
        for case in CASES
    ],
)
def test_labelled_claims_end_as_the_right_memory(runtime: Runtime, case: Case):
    labels = LabelledExtractor()
    labels.load(case)
    assert replay(_labelled(runtime, labels), case) == []


def test_model_claims_are_scored_against_the_labels():
    case = next(case for case in CASES if case.id == "move-relative-last-month")
    first, second = case.episodes
    labels = LabelledExtractor()
    labels.load(case)
    right = labels.claims(second.text)[0].model_copy(
        update={"subject": "hareesh", "valid_from": "2025-08-15T00:00:00Z"}
    )
    wrong_month = right.model_copy(update={"valid_from": "2025-07-01"})
    extra = right.model_copy(update={"object_entity": "Mysuru"})
    perfect = score_claims(case, {first.text: labels.claims(first.text), second.text: [right]})
    assert perfect == {"labelled": 2, "predicted": 2, "matched": 2, "dated": 1, "dated_right": 1}
    noisy = score_claims(case, {second.text: [wrong_month, extra]})
    assert noisy == {"labelled": 2, "predicted": 2, "matched": 1, "dated": 1, "dated_right": 0}
