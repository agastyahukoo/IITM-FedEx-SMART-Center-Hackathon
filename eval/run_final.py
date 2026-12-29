import argparse
import asyncio
import json
import os
import platform
import resource
import statistics
import subprocess
import time
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context
from pathlib import Path
from typing import Any

from eval.challenge.score import examine
from eval.final.cases import HERE, generate
from eval.final.supplement import supplement
from eval.inprocess import ROOT, Runner, prepare_database, settings_for
from eval.model_mode import model_for
from eval.strict import strict_summary
from tracer.model.client import ModelClient

LIMIT_S = 900
BLOCKING = (
    "unsafe_edit",
    "incorrect_edit",
    "unlabelled_edit",
    "incorrect_non_edit_advice",
    "silent_abstention",
)
PAIRED = ("f01", "f11", "f06", "f18", "b04", "f25")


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


def run_by_rules(suite: Path, labels: list[str], work: Path, jobs: int) -> dict[str, dict[str, Any]]:
    parts = [labels[n::jobs] for n in range(jobs) if labels[n::jobs]]
    with ProcessPoolExecutor(len(parts), mp_context=get_context("spawn")) as pool:
        waiting = [
            pool.submit(run_part, str(suite), part, str(work), f"tracer_final_{n}")
            for n, part in enumerate(parts)
        ]
        return {label: r for w in waiting for label, r in w.result().items()}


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
        "strict": strict_summary(results),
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
            "p50": percentile(seconds, 0.50),
            "p95": percentile(seconds, 0.95),
            "p99": percentile(seconds, 0.99),
            "samples": len(seconds),
        },
    }


def challenge_of(package: dict[str, Any]) -> dict[str, Any] | None:
    found = package.get("challenge")
    if not found or not package["recommendation"].get("proposed_change"):
        return None
    roles = {s["role"]: s for s in found["scenarios"]}
    control, proof = roles.get("control"), roles.get("change_proof")
    return {
        "available": found["status"] == "available",
        "extra_calls": found["source_reads"] + found["model_calls"],
        "control_unchanged": control["proposal"] == "still_supported" if control else None,
        "proof_withdraws": proof["proposal"] == "withheld" if proof else None,
        "ms": found["runtime_ms"],
    }


def challenged(results: dict[str, dict[str, Any]]) -> dict[str, Any]:
    found = [c for r in results.values() if "package" in r and (c := challenge_of(r["package"]))]
    return {
        "proposed_changes": len(found),
        "available": sum(c["available"] for c in found),
        "extra_calls": sum(c["extra_calls"] for c in found),
        **{
            name: {"held": sum(c[name] is True for c in found), "of": sum(c[name] is not None for c in found)}
            for name in ("control_unchanged", "proof_withdraws")
        },
        "slowest_ms": round(max((c["ms"] for c in found), default=0)),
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
        "cost_basis": sorted({d["cost_basis"] for d in declared}),
        "worker_cpu_seconds": round(sum(d["resources"].get("worker_cpu_seconds", 0) for d in declared), 2),
        "worker_peak_memory_mb": max(
            (d["resources"].get("worker_peak_memory_mb", 0) for d in declared), default=0
        ),
    }


def gate(summary: dict[str, Any]) -> list[str]:
    strict = summary["strict"]
    broken = [f"crashed: {', '.join(summary['crashed'])}"] if summary["crashed"] else []
    broken += [f"confidently wrong: {', '.join(summary['confidently_wrong'])}"] * bool(
        summary["confidently_wrong"]
    )
    broken += [
        f"{name}: {strict[name]}"
        for name in ("unsupported_packages", "wrong_high_confidence", "severity_errors", "false_merges")
        if strict[name]
    ]
    outcomes = strict.get("outcomes", {})
    broken += [f"{name}: {outcomes[name]}" for name in BLOCKING if outcomes.get(name)]
    reviewed = {label for label, reason in supplement()["reviewed_missed_edits"].items() if reason.strip()}
    if unreviewed := sorted(set(strict.get("missed_safe_edits", [])) - reviewed):
        broken.append(f"missed safe edits without a recorded review: {', '.join(unreviewed)}")
    if unlabelled := strict.get("severity_unlabelled"):
        broken.append(f"no severity label: {', '.join(unlabelled)}")
    if strict["scored"] != strict["total"]:
        broken.append(f"only {strict['scored']} of {strict['total']} cases were scored")
    for group in ("diagnosable", "boundary"):
        score = summary[group].get("verdict", {"right": 0, "of": 0})
        if score["right"] != score["of"]:
            broken.append(f"{group} verdicts: {score['right']} of {score['of']}")
    return broken


def commit() -> str:
    done = subprocess.run(
        ["git", "describe", "--always", "--dirty"], cwd=ROOT, capture_output=True, text=True
    )
    return done.stdout.strip() or "unknown"


def machine() -> dict[str, Any]:
    return {
        "platform": platform.platform(),
        "python": platform.python_version(),
        "processors": os.cpu_count(),
        "timeout_s": LIMIT_S,
        "peak_memory_mb": round(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss / 1024),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the frozen final cases once and score them.")
    parser.add_argument("--output", type=Path, help="A new folder, runs/final/rules when left out")
    parser.add_argument("--jobs", type=int, default=min(4, os.cpu_count() or 1))
    parser.add_argument("--only", nargs="*", help="Labels to run; every case when left out")
    parser.add_argument("--packages", action="store_true", help="Keep every package beside the scores")
    parser.add_argument(
        "--gate", action="store_true", help="Fail when a case crashes or the strict score finds an error"
    )
    parser.add_argument(
        "--model", action="store_true", help="Run the paired subset with the verified local model"
    )
    args = parser.parse_args()
    args.output = args.output or ROOT / "runs/final" / ("model" if args.model else "rules")
    if args.output.exists():
        parser.error(f"{args.output} holds an earlier run, which is never replaced")
    suite = args.output / "suite"
    if generate(suite) != json.loads((HERE / "frozen.json").read_text())["cases"]:
        parser.error("the generated cases differ from the frozen ones")
    keys = {p.stem: json.loads(p.read_text()) for p in sorted((suite / "answers").glob("*.json"))}
    labels = args.only or (list(PAIRED) if args.model else list(keys))
    client, checked = asyncio.run(model_for("local" if args.model else "rules"))
    if client is not None:
        ran = run_with_model(suite, labels, args.output / "work", client)
    else:
        ran = run_by_rules(suite, labels, args.output / "work", args.jobs)
    results = {}
    for label in labels:
        r = ran[label]
        scored = {"outcome": "crashed"} if "crashed" in r else examine(keys[label], r["package"])
        results[label] = {**scored, "seconds": round(r["seconds"], 2)}
        if "crashed" in r:
            results[label]["error"] = r["crashed"]
        elif args.packages:
            (args.output / f"{label}.json").write_text(json.dumps(r["package"], indent=1, default=str))
    summary = {
        "commit": commit(),
        "model": checked,
        "machine": machine(),
        **summarise(results, keys),
        "challenge": challenged(ran),
        "usage": usage(ran),
    }
    (args.output / "summary.json").write_text(json.dumps(summary, indent=1) + "\n")
    (args.output / "cases.json").write_text(json.dumps(results, indent=1) + "\n")
    print(json.dumps(summary, indent=1))
    if args.gate and (broken := gate(summary)):
        raise SystemExit("the gate is closed: " + "; ".join(broken))


if __name__ == "__main__":
    main()
