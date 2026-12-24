import argparse
import json
import sys
from pathlib import Path
from typing import Any

import httpx

from eval.run_bundle import export_run, login, run_bundle

ANSWERS = Path(__file__).parent / "answers"


def observed(package: dict[str, Any]) -> dict[str, Any]:
    impact = package["investigation"]["impact"]
    hypotheses = package["investigation"]["hypotheses"]
    recommendation = package["recommendation"]
    obs = package["observation"]
    deployment_ids = {
        key
        for c in package["diagnosis"]["claims"]
        if c["relation"] == "initiated"
        for key in c["supporting_ids"]
    }
    grouped = {a["signal_id"] for a in obs["alerts"]}
    records = package["evidence"]["records"]
    return {
        "ungrouped": sorted(
            {
                r["values"]["resource"]["name"]
                for r in records
                if r["source_type"] == "alert" and r["evidence_id"] not in grouped
            }
        ),
        "initiating_change": sorted(
            {
                r["values"]["revision"]
                for r in records
                if r["source_type"] == "deployment_event" and r["evidence_id"] in deployment_ids
            }
        ),
        "rejected_rival": sorted(
            h["mechanism"] for h in hypotheses if h["status"] == "rejected" and h["evidence_against"]
        ),
        "supported_mechanism": sorted(
            h["mechanism"] for h in hypotheses if h["status"] == "supported" and h["source"] != "generic"
        ),
        "no_known_mechanism": any(
            h["source"] == "generic" and h["status"] == "supported" for h in hypotheses
        ),
        "recommendation_status": recommendation["status"],
        "advice_grade": recommendation.get("advice_grade"),
        "verdict": str(package["observation"]["verdict"]).upper(),
        "severity": package["observation"]["severity"]["level"],
        "failure_class": package["diagnosis"]["failure_class"],
        "first_failing_component": package["observation"]["locations"]["first_failing_component"],
        "cause_grade": package["diagnosis"]["cause_grade"],
        "impact_confirmed": sorted(i["asset"] for i in impact if i["status"] == "confirmed_affected"),
        "impact_at_risk": sorted(i["asset"] for i in impact if i["status"] == "at_risk"),
    }


def mismatches(expected: dict[str, Any], package: dict[str, Any]) -> list[str]:
    actual = observed(package)
    problems = []
    for key, value in expected.items():
        if key == "forbidden_strings":
            continue
        if key not in actual:
            problems.append(f"Unsupported expectation: {key}")
            continue
        if key in {"supported_mechanism", "initiating_change", "rejected_rival"}:
            if key == "rejected_rival" and value == "late_source":
                value = "source_unavailable_or_incomplete"
            if value not in actual[key]:
                problems.append(f"{key}: expected {value!r} among {actual[key]!r}")
            continue
        want = sorted(value) if isinstance(value, list) else value
        allowed = want.split("_or_") if isinstance(want, str) else [want]
        if actual[key] not in allowed:
            problems.append(f"{key}: expected {want!r}, got {actual[key]!r}")
    text = json.dumps(package)
    problems += [f"leaked {s!r}" for s in expected.get("forbidden_strings", []) if s in text]
    return problems


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run every mounted evaluation bundle and compare with its expected answer."
    )
    parser.add_argument("--api", default="http://localhost:8080/api/v1")
    parser.add_argument("--user", default="reviewer")
    parser.add_argument("--password", default="change-me-now")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--timeout", type=int, default=1200)
    parser.add_argument("--output", type=Path, help="Save JSON, HTML, trace and usage per run")
    args = parser.parse_args()
    failures = 0
    checked = set()
    if args.repeats < 1:
        parser.error("repeats must be positive")
    answers = {f.stem: f for f in ANSWERS.glob("*.json")}
    with httpx.Client(base_url=args.api, timeout=30) as client:
        csrf = login(client, args.user, args.password)
        for bundle in sorted(client.get("/bundles").json(), key=lambda b: b["label"]):
            answer_file = answers.get(bundle["label"])
            if answer_file is None:
                continue
            checked.add(answer_file.stem)
            expected = json.loads(answer_file.read_text())
            runs = []
            for _ in range(args.repeats):
                result = run_bundle(client, csrf, bundle["bundle_handle"], args.timeout)
                if args.output:
                    print(bundle["label"], export_run(client, args.output, result))
                runs.append(result["package"])
            problems = [f"run {i}: {m}" for i, p in enumerate(runs, 1) for m in mismatches(expected, p)]
            stable = len({json.dumps(observed(p), sort_keys=True) for p in runs}) == 1
            if not stable:
                problems.append("results differ between repeated runs")
            failures += bool(problems)
            print(
                f"{'PASS' if not problems else 'FAIL'} {bundle['label']}"
                + "".join(f"\n    {p}" for p in problems)
            )
    missing = {f.stem for f in ANSWERS.glob("*.json")} - checked
    if missing:
        print("Missing evaluation bundles:", ", ".join(sorted(missing)))
    sys.exit(1 if failures or missing or not checked else 0)


if __name__ == "__main__":
    main()
