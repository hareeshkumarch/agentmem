from __future__ import annotations

import uuid

from agentmem_server.services.runtime import Runtime
from agentmem_server.store.scopes import ensure_project

from benchmark.drift import evaluate
from benchmark.drift_scenarios import KINDS, generate


def test_drift_suite_scores_every_kind(runtime: Runtime):
    with runtime.db.transaction(system=True) as conn:
        project = ensure_project(conn, "drift-" + uuid.uuid4().hex)
    results = evaluate(runtime, project, generate(per_kind=2, seed=3), k=10)
    ours = results["agentmem"]
    assert ours["overall"]["accuracy"] == 1.0, ours["by_question"]
    assert {label.partition(":")[0] for label in ours["by_question"]} == set(KINDS)
    naive = results["latest_write_baseline"]["by_question"]
    for kind in ["late_news", "retraction", "trust", "many_with_retraction"]:
        assert naive[kind]["right"] == 0
    assert naive["moves:as_of"]["right"] == 0
    assert naive["correction"]["accuracy"] == 1.0
