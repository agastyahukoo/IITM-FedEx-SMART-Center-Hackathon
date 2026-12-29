import argparse
import asyncio
import json
import statistics
from pathlib import Path
from typing import Any

from eval.challenge.foreign import build
from eval.challenge.score import FIELDS, crashed, judge, load_answers, summarise
from eval.inprocess import ROOT, Engines, Runner, prepare_database, settings_for
from tracer.model.client import ModelClient

SUITES = {"challenge": ROOT / "eval/challenge", "holdout": ROOT / "eval/challenge_holdout"}
FOREIGN = ROOT / "runs/foreign"


async def score_suite(
    suite: Path, engines: Engines, runs_dir: Path, model: ModelClient | None = None, **overrides: Any
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    answers = load_answers(suite)
    runner = Runner(engines, settings_for(suite / "cases", runs_dir, **overrides), model)
    results: dict[str, dict[str, Any]] = {}
    seconds = []
    for label, answer in answers.items():
        try:
            run = await runner.run(label)
        except Exception as error:
            results[label] = crashed(answer, error)
            continue
        seconds.append(run.seconds)
        results[label] = judge(answer, run.package)
    summary = summarise(results, answers)
    summary["mean_run_s"] = round(statistics.mean(seconds), 2) if seconds else None
    ordered = sorted(seconds)
    summary["latency_s"] = (
        {
            f"p{percent}": round(ordered[min(len(ordered) - 1, len(ordered) * percent // 100)], 2)
            for percent in (50, 95, 99)
        }
        if ordered
        else {}
    )
    return summary, results


def table(summary: dict[str, Any]) -> str:
    lines = ["| Field | Score |", "|---|---:|"]
    lines += [f"| {f} | {summary['per_field'][f]} |" for f in FIELDS]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Score the challenge suite or the sealed holdout in process."
    )
    parser.add_argument("--suite", choices=sorted(SUITES), default="challenge")
    parser.add_argument("--details", action="store_true", help="Print per-case results (challenge only)")
    parser.add_argument(
        "--foreign",
        action="store_true",
        help="Re-express each case as Airflow, BigQuery and Cloud Logging exports first",
    )
    parser.add_argument("--database", default="tracer_challenge")
    parser.add_argument("--output", type=Path, default=ROOT / "runs/challenge")
    args = parser.parse_args()
    if args.suite == "holdout" and args.details:
        parser.error("per-case holdout results stay sealed")
    engines = prepare_database(args.database)
    suite = build(SUITES[args.suite], FOREIGN / args.suite) if args.foreign else SUITES[args.suite]
    summary, results = asyncio.run(score_suite(suite, engines, args.output / "work"))
    name = f"{args.suite}_foreign" if args.foreign else args.suite
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / f"{name}_summary.json").write_text(json.dumps(summary, indent=1))
    if args.suite == "challenge":
        (args.output / f"{name}_cases.json").write_text(json.dumps(results, indent=1, default=str))
    print(table(summary))
    print(json.dumps({k: v for k, v in summary.items() if k != "per_field"}, indent=1))
    if args.details:
        for label, result in results.items():
            wrong = [f for f, ok in result["scores"].items() if ok is False]
            print(f"{'PASS' if not wrong else 'FAIL'} {label} {' '.join(wrong)}")


if __name__ == "__main__":
    main()
