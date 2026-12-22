from __future__ import annotations

from benchmark.repeat import measures, spread, summarise


def _run(search_p50: float, throughput: float) -> dict[str, object]:
    return {
        "facts_written": 10,
        "embedder": "hashing",
        "write_throughput_per_s": throughput,
        "search": {"count": 5, "p50_ms": search_p50, "p95_ms": search_p50 * 2},
        "environment": {"cpu_count": 4},
    }


def test_measures_keeps_timings_and_rates_only():
    assert measures(_run(10.0, 80.0)) == {
        "write_throughput_per_s": 80.0,
        "search.p50_ms": 10.0,
        "search.p95_ms": 20.0,
    }


def test_spread_reports_mean_deviation_and_range():
    assert spread([10.0, 12.0, 14.0]) == {"mean": 12.0, "stdev": 2.0, "min": 10.0, "max": 14.0}


def test_summary_combines_runs_by_measure():
    summary = summarise([_run(10.0, 80.0), _run(14.0, 90.0)], [7, 8])
    assert summary["runs"] == 2 and summary["seeds"] == [7, 8]
    assert summary["spread"]["search.p50_ms"] == {"mean": 12.0, "stdev": 2.83, "min": 10.0, "max": 14.0}
    assert summary["spread"]["write_throughput_per_s"]["mean"] == 85.0
