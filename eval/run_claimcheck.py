import argparse
import asyncio
import json
from pathlib import Path
from typing import Any

from eval.claimcheck import abstained, against, summarise, unsupported
from eval.inprocess import ROOT, Runner, prepare_database, settings_for
from eval.model_mode import ModelRequestFailed, add_argument, model_for
from eval.semantic import semantic_issues

SUITES = {
    "fresh": (ROOT / "eval/fresh/bundles", ROOT / "eval/fresh/expected.json", "cases"),
    "repair": (ROOT / "eval/repair/bundles", None, None),
    "review4": (ROOT / "eval/review4/bundles", ROOT / "eval/review4/expected.json", "bundles"),
    "challenge": (ROOT / "eval/challenge/cases", None, None),
    "holdout": (ROOT / "eval/challenge_holdout/cases", None, None),
}


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Check every claim, citation and action target independently of the scorer"
    )
    parser.add_argument("--suite", choices=sorted(SUITES), default="fresh")
    parser.add_argument("--output", type=Path, default=ROOT / "runs/claimcheck")
    parser.add_argument("--database", default="tracer_claimcheck_tmp")
    parser.add_argument("--milestone", type=int, choices=[1, 2], default=2)
    add_argument(parser)
    args = parser.parse_args()
    try:
        model, request = asyncio.run(model_for(args.model, args.allow_fallback))
    except ModelRequestFailed as error:
        raise SystemExit(f"MODEL VERIFICATION FAILED: {error}") from error
    root, expected_path, key = SUITES[args.suite]
    expected: dict[str, Any] = json.loads(expected_path.read_text())[key] if expected_path and key else {}
    labels = sorted(p.name for p in root.iterdir() if p.is_dir() and (p / "manifest.json").exists())
    out = args.output / args.suite
    out.mkdir(parents=True, exist_ok=True)
    runner = Runner(
        prepare_database(args.database), settings_for(root, out / "runs", milestone=args.milestone), model
    )
    results: dict[str, dict[str, Any]] = {}
    for label in labels:
        package = asyncio.run(runner.run(label)).package
        (out / f"{label}.json").write_text(json.dumps(package, indent=1, default=str))
        result: dict[str, Any] = {
            "unsupported": unsupported(package) + [f"{c}: {m}" for c, m in semantic_issues(package)],
            "abstained": abstained(package),
        }
        if label in expected and "mechanisms" not in expected[label]:
            result["fields"] = {"verdict": package["observation"]["verdict"] == expected[label]["verdict"]}
        elif label in expected:
            result |= {
                "kind": expected[label]["kind"],
                "origin": expected[label]["origin"],
                "fields": against(package, expected[label]),
            }
        results[label] = result
        failed = [k for k, ok in result.get("fields", {}).items() if not ok]
        print(
            f"{'PASS' if not failed and not result['unsupported'] else 'FAIL'} {label} {' '.join(failed)} {'; '.join(result['unsupported'])}".rstrip()
        )
    summary = summarise(results) | {"model_request": request}
    (out / "results.json").write_text(json.dumps({"summary": summary, "cases": results}, indent=1))
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
