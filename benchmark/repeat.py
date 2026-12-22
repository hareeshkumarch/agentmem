from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def run_once(args: list[str], seed: int) -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as folder:
        out = Path(folder) / "run.json"
        subprocess.run(
            [sys.executable, "-m", "benchmark.latency", *args, "--seed", str(seed), "--out", str(out)],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        result: dict[str, Any] = json.loads(out.read_text())
    return result


def measures(run: dict[str, Any]) -> dict[str, float]:
    found: dict[str, float] = {}
    for key, value in run.items():
        if key == "environment":
            continue
        if isinstance(value, dict):
            for inner, number in value.items():
                if inner.endswith("_ms"):
                    found[f"{key}.{inner}"] = float(number)
        elif key.endswith("_per_s") or key.endswith("_seconds"):
            found[key] = float(value)
    return found


def spread(values: list[float]) -> dict[str, float]:
    return {
        "mean": round(statistics.fmean(values), 2),
        "stdev": round(statistics.stdev(values), 2) if len(values) > 1 else 0.0,
        "min": round(min(values), 2),
        "max": round(max(values), 2),
    }


def summarise(runs: list[dict[str, Any]], seeds: list[int]) -> dict[str, Any]:
    per_run = [measures(run) for run in runs]
    names = sorted(set.intersection(*(set(found) for found in per_run)))
    return {
        "recorded_at": datetime.now(UTC).isoformat(),
        "runs": len(runs),
        "seeds": seeds,
        "facts_written": runs[0]["facts_written"],
        "embedder": runs[0]["embedder"],
        "spread": {name: spread([found[name] for found in per_run]) for name in names},
        "per_run": per_run,
        "environment": runs[0]["environment"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="repeat the latency benchmark on freshly seeded databases and report mean, spread and range"
    )
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--out", required=True)
    known, passthrough = parser.parse_known_args()
    if known.runs < 2:
        parser.error("--runs must be at least 2 to report a spread")
    if "--seed" in passthrough or "--out" in passthrough or "--reuse" in passthrough:
        parser.error("--seed and --out are set per run, and --reuse would measure one database")
    seeds = [known.seed + index for index in range(known.runs)]
    runs = []
    for seed in seeds:
        runs.append(run_once(passthrough, seed))
        print(f"run with seed {seed} done", file=sys.stderr)
    summary = summarise(runs, seeds)
    Path(known.out).write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary["spread"], indent=2))


if __name__ == "__main__":
    main()
