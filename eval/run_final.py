import argparse
import asyncio
import json
import os
import statistics
import subprocess
import time
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context
from pathlib import Path
from typing import Any

from eval.challenge.score import examine
from eval.final.cases import HERE, generate
from eval.inprocess import ROOT, Runner, prepare_database, settings_for
from tracer.model.client import ModelClient

LIMIT_S = 900


def run_part(suite: str, labels: list[str], work: str, database: str) -> dict[str, dict[str, Any]]:
    runner = Runner(prepare_database(database), settings_for(Path(suite) / "cases", Path(work) / database))
    return asyncio.run(run_labels(runner, labels))


async def run_labels(runner: Runner, labels: list[str]) -> dict[str, dict[str, Any]]:
    done: dict[str, dict[str, Any]] = {}
    for label in labels:
        started = time.monotonic()
        try:
            run = await asyncio.wait_for(runner.run(label), LIMIT_S)
            done[label] = {"package": run.package, "seconds": run.seconds}
        except Exception as error:
            done[label] = {
                "crashed": f"{type(error).__name__}: {str(error)[:300]}",
                "seconds": time.monotonic() - started,
            }
    return done


def run_with_model(
    suite: Path, labels: list[str], work: Path, model: ModelClient
) -> dict[str, dict[str, Any]]:
    runner = Runner(prepare_database("tracer_final_model"), settings_for(suite / "cases", work), model)
    return asyncio.run(run_labels(runner, labels))


def share(results: list[dict[str, Any]], check: str) -> dict[str, int]:
    scored = [r["checks"][check] for r in results if r.get("checks", {}).get(check) is not None]
    return {"right": sum(map(bool, scored)), "of": len(scored)}


def percentile(values: list[float], part: float) -> float:
    ranked = sorted(values)
    return round(ranked[min(len(ranked) - 1, int(part * len(ranked)))], 2)


def summarise(results: dict[str, dict[str, Any]], keys: dict[str, dict[str, Any]]) -> dict[str, Any]:
    regular = [r for label, r in results.items() if keys[label]["group"] != "boundary"]
    boundary = [r for label, r in results.items() if keys[label]["group"] == "boundary"]
    checks = sorted({c for r in results.values() for c in r.get("checks", {})})
    warranted = [r for label, r in results.items() if keys[label]["change"]]
    outcomes: dict[str, int] = {}
    for r in results.values():
        outcomes[r["outcome"]] = outcomes.get(r["outcome"], 0) + 1
    seconds = [r["seconds"] for r in results.values()]
    return {
        "cases": len(results),
        "crashed": sorted(label for label, r in results.items() if r["outcome"] == "crashed"),
        "diagnosable": {c: share(regular, c) for c in checks},
        "boundary": {c: share(boundary, c) for c in checks},
        "outcomes": dict(sorted(outcomes.items())),
        "useful_changes": {
            "right": sum(r["outcome"] == "correct_change" for r in warranted),
            "of": len(warranted),
        },
        "confidently_wrong": sorted(label for label, r in results.items() if r.get("confidently_wrong")),
        "seconds": {
            "median": round(statistics.median(seconds), 2),
            "p95": percentile(seconds, 0.95),
            "samples": len(seconds),
        },
    }


def usage(results: dict[str, dict[str, Any]]) -> dict[str, Any]:
    declared = [r["package"]["run_declaration"] for r in results.values() if "package" in r]
    totals = ("model_calls", "model_calls_completed", "repairs", "cache_hits", "retries", "denials")
    calls: dict[str, int] = {}
    for d in declared:
        for name, count in d["source_calls"].items():
            calls[name] = calls.get(name, 0) + count
    return {
        **{t: sum(d[t] for d in declared) for t in totals},
        "tokens": sum(sum(d["tokens"].values()) for d in declared),
        "source_calls": calls,
        "external_services": sorted({s for d in declared for s in d["external_services"]}),
    }


def commit() -> str:
    done = subprocess.run(
        ["git", "describe", "--always", "--dirty"], cwd=ROOT, capture_output=True, text=True
    )
    return done.stdout.strip() or "unknown"


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the frozen final cases once and score them.")
    parser.add_argument("--output", type=Path, default=ROOT / "runs/final/rules")
    parser.add_argument("--jobs", type=int, default=min(4, os.cpu_count() or 1))
    parser.add_argument("--only", nargs="*", help="Labels to run; every case when left out")
    parser.add_argument("--packages", action="store_true", help="Keep every package beside the scores")
    args = parser.parse_args()
    if args.output.exists():
        parser.error(f"{args.output} holds an earlier run, which is never replaced")
    suite = args.output / "suite"
    if generate(suite) != json.loads((HERE / "frozen.json").read_text())["cases"]:
        parser.error("the generated cases differ from the frozen ones")
    keys = {p.stem: json.loads(p.read_text()) for p in sorted((suite / "answers").glob("*.json"))}
    labels = args.only or list(keys)
    parts = [labels[n :: args.jobs] for n in range(args.jobs) if labels[n :: args.jobs]]
    with ProcessPoolExecutor(len(parts), mp_context=get_context("spawn")) as pool:
        waiting = [
            pool.submit(run_part, str(suite), part, str(args.output / "work"), f"tracer_final_{n}")
            for n, part in enumerate(parts)
        ]
        ran = {label: r for w in waiting for label, r in w.result().items()}
    results = {}
    for label in labels:
        r = ran[label]
        scored = {"outcome": "crashed"} if "crashed" in r else examine(keys[label], r["package"])
        results[label] = {**scored, "seconds": round(r["seconds"], 2)}
        if "crashed" in r:
            results[label]["error"] = r["crashed"]
        elif args.packages:
            (args.output / f"{label}.json").write_text(json.dumps(r["package"], indent=1, default=str))
    summary = {"commit": commit(), **summarise(results, keys), "usage": usage(ran)}
    (args.output / "summary.json").write_text(json.dumps(summary, indent=1) + "\n")
    (args.output / "cases.json").write_text(json.dumps(results, indent=1) + "\n")
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
