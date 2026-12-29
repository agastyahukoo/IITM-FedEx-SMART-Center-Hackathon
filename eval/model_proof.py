import argparse
import asyncio
import hashlib
import json
import os
import shutil
import statistics
import sys
from pathlib import Path
from typing import Any

import httpx

from eval.capacity import choose
from eval.inprocess import ROOT, keep_earlier
from eval.model_mode import ModelRequestFailed, model_for
from eval.paired.measure import decisive_reads, second_decisions
from eval.semantic import semantic_issues
from eval.stack import model_environment, run_alerts
from tracer.common.settings import get_settings

BUDGET_S = 900
ALERT = ROOT / "eval/live_example/alert.json"
LABELLED = json.loads((ROOT / "eval/paired/live_example.json").read_text())["decisive"]


def digest_of(folder: Path) -> str:
    h = hashlib.sha256()
    for path in sorted(p for p in folder.rglob("*") if p.is_file()):
        h.update(str(path.relative_to(folder)).encode())
        h.update(path.read_bytes())
    return h.hexdigest()


def substantive(package: dict[str, Any]) -> list[str]:
    found = []
    for role in package["ai_contribution"]["roles"]:
        decision = role.get("decision") or {}
        if role["role"] == "planner" and role["status"] == "used" and decision.get("influence") == "cited":
            found.append(
                f"planner selected {decision['selected_check']}; it returned {', '.join(decision['selected_evidence'][:6])},"
                f" cited by {', '.join(decision['cited_by'])} in the published diagnosis"
            )
    for claim in package["diagnosis"]["claims"]:
        if claim.get("origin") == "model" and claim.get("status") == "established":
            found.append(
                f"diagnostician claim {claim['claim_id']} was validated and published: {claim['statement'][:120]}"
            )
    return found


def events_of(folder: Path) -> list[dict[str, Any]]:
    rows = [json.loads(line) for line in (folder / "trace.ndjson").read_text().splitlines() if line]
    return [{"type": r["type"], "at": r["ts"], "payload": r} for r in rows]


def row(result: dict[str, Any]) -> dict[str, Any]:
    folder = Path(result["export"])
    package = json.loads((folder / "package.json").read_text())
    usage = json.loads((folder / "usage.json").read_text())
    declaration, diagnosis = package["run_declaration"], package["diagnosis"]
    roles = package["ai_contribution"]["roles"]
    return {
        "incident": result["incident"],
        "export": str(folder),
        "verdict": package["observation"]["verdict"],
        "first_failing_component": package["observation"]["locations"].get("first_failing_component"),
        "mechanism": diagnosis.get("leading_mechanism"),
        "grade": diagnosis.get("cause_grade"),
        "checks": len(
            package["investigation"].get("checks_done", []) or package["investigation"].get("checks", [])
        ),
        "review": package["review"]["decision_state"],
        "reasoning": package["identity"].get("reasoning"),
        "degraded_reasons": package["identity"].get("degraded_reasons", []),
        "roles": {r["role"]: r["status"] for r in roles},
        "decisions": {
            r["role"]: {k: v for k, v in (r.get("decision") or {}).items() if v not in (None, [], "none")}
            for r in roles
            if r["status"] in {"used", "rejected"}
        },
        "substantive": substantive(package),
        "attempts": {r["role"]: (r.get("decision") or {}).get("attempts", []) for r in roles},
        "second_decisions": second_decisions(package),
        "decisive": decisive_reads({"decisive": LABELLED}, package, events_of(folder)),
        "model_name": declaration.get("model_name"),
        "model_digest": declaration.get("model_digest"),
        "server_version": declaration.get("ollama_version"),
        "prompt_versions": package["ai_contribution"].get("prompt_versions")
        or declaration.get("prompt_versions"),
        "tokens": declaration["tokens"],
        "token_counts": declaration.get("token_counts"),
        "model_calls_attempted": declaration["model_calls"],
        "model_calls_completed": declaration.get("model_calls_completed"),
        "model_calls_failed": declaration["model_calls_failed"],
        "repairs": declaration.get("repairs"),
        "retries": usage.get("retries"),
        "tool_calls": sum(declaration["source_calls"].values()),
        "model_time_s": declaration.get("model_time_s"),
        "elapsed_s": declaration["elapsed_s"],
        "end_to_end_s": result["end_to_end_s"],
        "external_services": usage.get("external_services", []),
        "export_problems": result["export_problems"],
        "semantic_issues": [f"{c}: {m}" for c, m in semantic_issues(package)],
    }


def spread(values: list[float]) -> dict[str, float]:
    return {"mean": round(statistics.mean(values), 1), "min": min(values), "max": max(values)}


def verdict_of(rules: dict[str, Any], runs: list[dict[str, Any]], unchanged: bool) -> tuple[str, str]:
    keys = ("verdict", "first_failing_component")
    regressions = [
        f"{r['incident']}: {k} {r[k]} differs from rules-only {rules[k]}"
        for r in runs
        for k in keys
        if r[k] != rules[k]
    ]
    slow = [f"{r['incident']}: {r['end_to_end_s']} s" for r in runs if r["end_to_end_s"] > BUDGET_S]
    broken = [
        f"{r['incident']}: {p}" for r in [rules, *runs] for p in r["export_problems"] + r["semantic_issues"]
    ]
    pending = [r["incident"] for r in [rules, *runs] if r["review"] != "awaiting_review"]
    proved = [r for r in runs if r["substantive"]]
    for failed, reason in (
        (not unchanged, "the source folder changed during the runs"),
        (bool(broken), f"a package failed its checks: {broken[:2]}"),
        (bool(pending), f"a package is not awaiting review: {pending}"),
        (bool(slow), f"a model run exceeded {BUDGET_S} s: {slow}"),
        (bool(regressions), f"the model changed a verified conclusion: {regressions[:2]}"),
        (not proved, "no model run produced a contribution that reached the published diagnosis"),
    ):
        if failed:
            return "FAIL", reason
    return (
        "PASS",
        f"{len(proved)} of {len(runs)} model runs contributed evidence or a claim that the published diagnosis uses",
    )


def markdown(report: dict[str, Any]) -> str:
    rules, runs = report["rules_only"], report["model_runs"]
    columns = [
        "verdict",
        "first_failing_component",
        "mechanism",
        "grade",
        "checks",
        "tool_calls",
        "model_calls_attempted",
        "model_calls_completed",
        "end_to_end_s",
    ]
    lines = [
        f"# Model proof: {report['status']}",
        "",
        report["reason"],
        "",
        f"Model: {report['model'].get('name')} digest {report['model'].get('digest')} on server {report['model'].get('server_version')};"
        f" sampling {json.dumps(report['model'].get('configured'))}; profile {report['capacity'].get('profile')} ({report['capacity'].get('reason')}); mode {report['mode']}. Level {report['milestone']}, signed alert through the API, queue, gateway and worker.",
        "",
        "| Run | " + " | ".join(columns) + " | tokens in/out |",
        "|---|" + "---|" * (len(columns) + 1),
    ]
    after = [("rules only again", report["rules_only_after"])] if "rules_only_after" in report else []
    for name, r in [("rules only", rules), *[(f"model {n}", r) for n, r in enumerate(runs, 1)], *after]:
        lines.append(
            f"| {name} | "
            + " | ".join(str(r[c]) for c in columns)
            + f" | {r['tokens']['input']}/{r['tokens']['output']} |"
        )
    lines += ["", "## What the model contributed", ""]
    for n, r in enumerate(runs, 1):
        lines.append(f"- model {n}: " + ("; ".join(r["substantive"]) or "nothing that reached the diagnosis"))
        for role, decision in r["decisions"].items():
            lines.append(f"  - {role} ({r['roles'][role]}): {decision.get('effect', '')}")
        for a in r.get("second_decisions", []):
            told = a["verdict"] or a["fallback_reason"] or "; ".join(a["rejected"])
            lines.append(
                f"  - {a['purpose'].replace('_', ' ')} ({a['status']}): default {a['default_choice']}; model {a['model_choice']}; {told}; {a['consequence']}"
            )
    if "comparison" in report:
        reads = report["comparison"]["reads_to_all_decisive_records"]
        lines += [
            "",
            f"Reads before the decisive records: rules {reads['rules_only']}, model {reads['model']}.",
        ]
    lines += ["", f"Sources unchanged: {report['sources_unchanged']}.", ""]
    return "\n".join(lines)


def blocked(output: Path, reason: str) -> int:
    report = {"status": "BLOCKED", "reason": reason, "check": "model proof"}
    (output / "report.json").write_text(json.dumps(report, indent=1))
    (output / "report.md").write_text(f"# Model proof: BLOCKED\n\n{reason}\n")
    print(f"BLOCKED: {reason}")
    return 3


def select(profile: str) -> dict[str, Any]:
    url = os.environ.setdefault("TRACER_MODEL__URL", "http://127.0.0.1:11434")
    if profile == "configured":
        return {"profile": os.environ.get("TRACER_MODEL__PROFILE", "qwen3-8b"), "reason": "set by the caller"}
    chosen = choose(url, "qwen3-8b") if profile == "auto" else choose(url, profile)
    if chosen["profile"]:
        os.environ["TRACER_MODEL__PROFILE"] = chosen["profile"]
        os.environ["TRACER_MODEL__NAME"] = chosen["name"]
        os.environ["TRACER_MODEL__DIGEST"] = chosen["digest"]
        get_settings.cache_clear()
    return chosen


def prove(
    output: Path,
    repeats: int,
    milestone: int,
    sources: Path | None,
    timeout: int,
    profile: str = "auto",
    chosen: dict[str, Any] | None = None,
) -> int:
    keep_earlier(output)
    output.mkdir(parents=True)
    try:
        capacity = chosen or select(profile)
    except httpx.HTTPError as error:
        return blocked(output, f"the local model server did not answer: {str(error)[:200]}")
    (output / "capacity.json").write_text(json.dumps(capacity, indent=1))
    if not capacity["profile"]:
        return blocked(output, f"no usable model: {capacity['reason']}")
    try:
        _, request = asyncio.run(model_for("local"))
    except ModelRequestFailed as error:
        return blocked(output, f"model verification failed: {error}")
    if sources is None:
        sources = output / "sources"
        shutil.rmtree(sources, ignore_errors=True)
        shutil.copytree(ROOT / "eval/cases/golden_documented", sources / "zephyr-prod")
        (sources / "zephyr-prod/manifest.json").unlink()
    before = digest_of(sources)
    alert = json.loads(ALERT.read_text())
    common: dict[str, Any] = {
        "milestone": milestone,
        "sources": sources,
        "bundles": ROOT / "eval/cases",
        "timeout": timeout,
    }
    rules_report = run_alerts([alert], output=output / "rules", database="tracer_proof_rules_tmp", **common)
    model_report = run_alerts(
        [alert] * repeats,
        output=output / "model",
        database="tracer_proof_model_tmp",
        model=model_environment(),
        names=[f"model-{n}" for n in range(1, repeats + 1)],
        **common,
    )
    after_report = run_alerts(
        [alert], output=output / "rules-after", database="tracer_proof_rules_tmp", **common
    )
    rules, rules_after = row(rules_report["results"][0]), row(after_report["results"][0])
    runs = [row(r) for r in model_report["results"]]
    unchanged = digest_of(sources) == before
    status, reason = verdict_of(rules, runs, unchanged)
    report = {
        "status": status,
        "reason": reason,
        "milestone": milestone,
        "incident_budget_s": BUDGET_S,
        "model": request,
        "capacity": capacity,
        "mode": "degraded: slow hardware, roles may time out"
        if capacity.get("degraded")
        else "verified local model",
        "repeats": repeats,
        "rules_only": rules,
        "rules_only_after": rules_after,
        "order": ["rules only", *(f"model {n}" for n in range(1, repeats + 1)), "rules only again"],
        "cache": "each arm starts with an empty source cache; the model server keeps its prompt cache between the model runs",
        "model_runs": runs,
        "comparison": {
            "same_verdict": all(r["verdict"] == rules["verdict"] for r in runs),
            "same_first_failing_component": all(
                r["first_failing_component"] == rules["first_failing_component"] for r in runs
            ),
            "same_mechanism": all(r["mechanism"] == rules["mechanism"] for r in runs),
            "same_grade": all(r["grade"] == rules["grade"] for r in runs),
            "end_to_end_s": spread([r["end_to_end_s"] for r in runs]),
            "tokens_in": spread([r["tokens"]["input"] for r in runs]),
            "tokens_out": spread([r["tokens"]["output"] for r in runs]),
            "tool_calls": spread([r["tool_calls"] for r in runs]),
            "rules_only_end_to_end_s": spread([rules["end_to_end_s"], rules_after["end_to_end_s"]]),
            "rules_only_agrees_with_itself": all(
                rules[k] == rules_after[k]
                for k in ("verdict", "first_failing_component", "mechanism", "grade")
            ),
            "reads_to_all_decisive_records": {
                "rules_only": rules["decisive"]["all_decisive_read"],
                "model": [r["decisive"]["all_decisive_read"] for r in runs],
            },
            "runs_with_fallback": sum(
                any(s in {"rejected", "unavailable", "timed_out"} for s in r["roles"].values()) for r in runs
            ),
        },
        "totals": {
            "model_calls_attempted": sum(r["model_calls_attempted"] for r in runs),
            "model_calls_completed": sum(r["model_calls_completed"] or 0 for r in runs),
            "model_calls_failed": sum(r["model_calls_failed"] for r in runs),
            "input_tokens": sum(r["tokens"]["input"] for r in runs),
            "output_tokens": sum(r["tokens"]["output"] for r in runs),
        },
        "sources_unchanged": unchanged,
    }
    (output / "report.json").write_text(json.dumps(report, indent=1))
    (output / "report.md").write_text(markdown(report))
    print(markdown(report))
    return 0 if status == "PASS" else 1


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Send one signed Level 1 alert through the real stack rules-only, then repeatedly with the verified local model, and require a model contribution that the published diagnosis uses"
    )
    parser.add_argument("--output", type=Path, default=ROOT / "runs/model_proof")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--milestone", type=int, choices=(1, 2), default=1)
    parser.add_argument("--sources", type=Path, default=None)
    parser.add_argument("--timeout", type=int, default=BUDGET_S)
    parser.add_argument("--profile", choices=("auto", "qwen3-8b", "qwen3-4b", "configured"), default="auto")
    args = parser.parse_args()
    sys.exit(
        prove(args.output.resolve(), args.repeats, args.milestone, args.sources, args.timeout, args.profile)
    )


if __name__ == "__main__":
    main()
