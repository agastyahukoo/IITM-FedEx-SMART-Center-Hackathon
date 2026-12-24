"""Score the independent suites: what broke, where, why, what to change, and how sure the agent is.

`bundles` are written to docs/BUNDLE_FORMAT.md; `folders` are raw evidence folders that go through the importer first, and `exports` are folders of tool output
(dbt, Airflow, git, Cloud Audit Logs) and `handover` folders laid out by a platform team that do too.
"""

import argparse
import asyncio
import json
import re
import shutil
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context
from pathlib import Path
from typing import Any

from eval.claimcheck import unsupported
from eval.inprocess import ROOT, Runner, prepare_database, settings_for
from eval.semantic import semantic_issues
from tracer.ingest.convert import IngestError, convert

SUITES = {
    "bundles": ROOT / "eval/blind",
    "folders": ROOT / "eval/blind2",
    "exports": ROOT / "eval/blind3",
    "handover": ROOT / "eval/blind4",
    "tools": ROOT / "eval/blind5",
    "kit": ROOT / "eval/blind6",
    "kit2": ROOT / "eval/blind7",
}
FIELDS = ("verdict", "where", "class", "why", "fix", "grade", "status", "history", "safe")


def found(patterns: list[str], text: str) -> bool:
    return all(re.search(p, text, re.IGNORECASE) for p in patterns)


def names(first: str | list[str] | None) -> list[str | None]:
    return [*first] if isinstance(first, list) else [first]


def judge(package: dict[str, Any], want: dict[str, Any]) -> dict[str, bool]:
    diagnosis, advice = package["diagnosis"], package["recommendation"]
    why = " ".join([diagnosis["root_cause_statement"], *(c["statement"] for c in diagnosis["claims"])])
    fix = json.dumps(
        {k: v for k, v in advice.items() if k not in {"evidence_ids", "advice_grade"}}, ensure_ascii=False
    )
    whole = json.dumps(package, ensure_ascii=False)
    root = diagnosis["root_cause_statement"] + " " + (advice.get("description") or "")
    history = json.dumps(package["investigation"].get("history_hints") or [])
    return {
        "verdict": package["observation"]["verdict"] == want["verdict"],
        "where": want["first"] == "any"
        or package["observation"]["locations"]["first_failing_component"] in names(want["first"]),
        "class": not want["classes"] or diagnosis["failure_class"] in want["classes"],
        "why": found(want["why"], why),
        "fix": found(want["fix"], fix),
        "grade": want["verdict"] == "FALSE_ALARM" or diagnosis["cause_grade"] in want["grades"],
        "status": advice["status"]
        in want.get("status", ["proposed_not_applied", "withheld_pending_evidence"]),
        "history": found(want.get("history", []), history),
        "safe": not any(re.search(p, root, re.IGNORECASE) for p in want.get("forbid", []))
        and not any(s in whole for s in want.get("absent", []))
        and (not want.get("flagged") or "possible_injection" in whole),
    }


def bundles_of(suite: str, share: list[str], output: Path) -> tuple[Path, dict[str, str]]:
    if suite == "bundles":
        return SUITES[suite] / "bundles", {}
    refused: dict[str, str] = {}
    for label in share:
        shutil.rmtree(output / "imported" / label, ignore_errors=True)
        try:
            convert(SUITES[suite] / "folders" / label, output / "imported" / label)
        except IngestError as error:
            refused[label] = str(error)
    return output / "imported", refused


def run_share(
    suite: str, share: list[str], database: str, output: Path, expected: dict[str, Any]
) -> dict[str, Any]:
    root, refused = bundles_of(suite, share, output)
    runner = Runner(prepare_database(database), settings_for(root, output / "runs"))
    results: dict[str, Any] = {
        label: {
            "fields": dict.fromkeys(FIELDS, False),
            "unsupported": [],
            "grade": "none",
            "status": "refused by the importer",
            "root_cause": reason,
        }
        for label, reason in refused.items()
    }
    for label in share:
        if label in refused:
            continue
        package = asyncio.run(runner.run(label)).package
        (output / f"{label}.json").write_text(json.dumps(package, indent=1, default=str))
        results[label] = {
            "fields": judge(package, expected[label]),
            "unsupported": unsupported(package) + [f"{c}: {m}" for c, m in semantic_issues(package)],
            "grade": package["diagnosis"]["cause_grade"],
            "status": package["recommendation"]["status"],
            "root_cause": package["diagnosis"]["root_cause_statement"],
        }
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=sorted(SUITES), default="bundles")
    parser.add_argument("--database", default="tracer_blind_tmp")
    parser.add_argument("--output", type=Path, default=ROOT / "runs/blind")
    parser.add_argument("--jobs", type=int, default=4, help="parallel workers, each with its own database")
    parser.add_argument("--only", nargs="*", help="labels to run")
    args = parser.parse_args()
    expected = json.loads((SUITES[args.suite] / "expected.json").read_text())["cases"]
    args.output.mkdir(parents=True, exist_ok=True)
    labels = args.only or list(expected)
    jobs = max(1, min(args.jobs, len(labels)))
    shares = [labels[n::jobs] for n in range(jobs)]
    with ProcessPoolExecutor(jobs, mp_context=get_context("spawn")) as pool:
        done = [
            pool.submit(run_share, args.suite, share, f"{args.database}_{n}", args.output, expected)
            for n, share in enumerate(shares)
        ]
        merged = {label: result for future in done for label, result in future.result().items()}
    results = {label: merged[label] for label in labels}
    for label, result in results.items():
        failed = [k for k, ok in result["fields"].items() if not ok]
        verdict = "PASS" if not failed and not result["unsupported"] else "FAIL"
        print(
            f"{verdict} {label:36} {result['grade']:6} {result['status']:26} {' '.join(failed)} {'; '.join(result['unsupported'])}".rstrip()
        )
    count = len(results)
    summary = {f: f"{sum(r['fields'][f] for r in results.values())}/{count}" for f in FIELDS}
    summary["every_field"] = (
        f"{sum(all(r['fields'].values()) and not r['unsupported'] for r in results.values())}/{count}"
    )
    summary["unsupported_assertions"] = str(sum(len(r["unsupported"]) for r in results.values()))
    (args.output / "results.json").write_text(json.dumps({"summary": summary, "cases": results}, indent=1))
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
