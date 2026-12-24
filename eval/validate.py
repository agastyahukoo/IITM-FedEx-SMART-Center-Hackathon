import argparse
import json
import re
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from eval.claimcheck import unsupported
from eval.export_check import FILES, check_export
from eval.inprocess import ROOT
from eval.semantic import semantic_issues

EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")
SECRET = re.compile(
    r"(AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----|ghp_[A-Za-z0-9]{30,}|xox[bap]-[\w-]{10,}"
    r"|sk-[A-Za-z0-9]{20,}|eyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]{10,}|(?i:password|passwd|secret|api[_-]?key)\s*[:=]\s*[^\s\"',;\[]{6,})"
)
FINISHED = {"used", "rejected", "unavailable", "timed_out", "disabled", "skipped"}
BUDGET_S = 900
Check = Callable[[Path, dict[str, Any]], list[str]]


def schema_links_and_formats(folder: Path, package: dict[str, Any]) -> list[str]:
    return [p for p in check_export(folder) if "differs from package.json" not in p]


def views_agree(folder: Path, package: dict[str, Any]) -> list[str]:
    return [p for p in check_export(folder) if "differs from package.json" in p]


def citations_mean_something(folder: Path, package: dict[str, Any]) -> list[str]:
    return unsupported(package)


def semantics_rederived(folder: Path, package: dict[str, Any]) -> list[str]:
    return [f"{code}: {message}" for code, message in semantic_issues(package)]


def decision_state(folder: Path, package: dict[str, Any]) -> list[str]:
    problems = []
    if package["review"]["decision_state"] != "awaiting_review":
        problems.append(f"review state is {package['review']['decision_state']}, not awaiting_review")
    if package["recommendation"]["status"] == "applied":
        problems.append("a recommendation is marked applied")
    if package["identity"]["milestone"] == 1 and package["recommendation"]["status"] != "none":
        problems.append("Level 1 package proposes a change")
    return problems


PARTS = {
    "affected_components": "affected components",
    "risks": "risks",
    "prerequisites": "prerequisites",
    "validation": "validation",
    "stop_conditions": "stop conditions",
}


def proposal_is_complete(folder: Path, package: dict[str, Any]) -> list[str]:
    advice = package["recommendation"]
    if advice["status"] != "proposed_not_applied":
        return [
            f"advice that proposes nothing lists {PARTS[part]}"
            for part in ("affected_components", "stop_conditions")
            if advice.get(part)
        ]
    problems = [f"the proposal has no {name}" for part, name in PARTS.items() if not advice.get(part)]
    if not advice["rollback"].strip():
        problems.append("the proposal has no rollback")
    problems += [
        f"a check does not read as one: {line[:60]}"
        for line in advice["validation"]
        if not line.startswith("Proposed check: ")
    ]
    problems += [
        f"a stop condition does not read as one: {line[:60]}"
        for line in advice.get("stop_conditions") or []
        if not re.match(r"Stop (?:if|before|waiting)\b", line)
    ]
    rest = {k: v for k, v in package.items() if k != "recommendation"}
    known = json.dumps(rest)
    return problems + [
        f"no record names the affected component {c['name']}"
        for c in advice.get("affected_components") or []
        if json.dumps(c["name"])[1:-1] not in known
    ]


def privacy(folder: Path, package: dict[str, Any]) -> list[str]:
    found = []
    for name in FILES:
        path = folder / name
        if path.exists():
            text = path.read_text()
            found += [
                f"{name}: email-like text {m[:3]}…"
                for m in EMAIL.findall(text)
                if not m.lower().endswith("gserviceaccount.com")
            ]
            found += [f"{name}: credential-like text {m.group(0)[:6]}…" for m in SECRET.finditer(text)]
    return found


def gaps_are_stated(folder: Path, package: dict[str, Any]) -> list[str]:
    diagnosis = package["diagnosis"]
    if package["observation"]["verdict"] != "REAL":
        return []
    if diagnosis["cause_grade"] != "High" and not (
        diagnosis["missing_checks"]
        or diagnosis["open_questions"]
        or package["investigation"]["coverage_gaps"]
    ):
        return [f"grade {diagnosis['cause_grade']} with no missing check, open question or coverage gap"]
    return []


def timing(folder: Path, package: dict[str, Any]) -> list[str]:
    elapsed = package["run_declaration"]["elapsed_s"]
    return [f"elapsed {elapsed} s exceeds the {BUDGET_S} s incident budget"] if elapsed > BUDGET_S else []


def model_contribution(folder: Path, package: dict[str, Any]) -> list[str]:
    roles = package["ai_contribution"]["roles"]
    problems = [f"{r['role']} has status {r['status']}" for r in roles if r["status"] not in FINISHED]
    used = any(r["status"] == "used" for r in roles)
    reasoning = package["identity"].get("reasoning", "rules_only")
    if used != (reasoning == "model"):
        problems.append(
            f"reasoning is {reasoning} but used roles are {[r['role'] for r in roles if r['status'] == 'used']}"
        )
    if not used and any(c.get("origin") == "model" for c in package["diagnosis"]["claims"]):
        problems.append("a model claim appears although no role was used")
    if not used and any(n.get("source") == "model" for n in package["diagnosis"].get("narrative") or []):
        problems.append("model narrative appears although no role was used")
    return problems


def severity_is_justified(folder: Path, package: dict[str, Any]) -> list[str]:
    verdict, severity = package["observation"]["verdict"], package["observation"]["severity"]
    if verdict == "FALSE_ALARM":
        return [] if severity["level"] == "None" else [f"a false alarm carries severity {severity['level']}"]
    if verdict == "INCONCLUSIVE":
        return [] if severity["rule"] else ["no reason is given for the missing severity"]
    problems = [f"a {verdict} incident is {severity['level']}"] if severity["level"] == "Unassessed" else []
    factors = severity.get("factors") or []
    if len(factors) != 6:
        problems.append(f"{len(factors)} severity factors instead of 6")
    unproven = [f["name"] for f in factors if f["raises"] and not f["evidence_ids"]]
    return problems + [f"severity is raised without evidence by {name}" for name in unproven]


def trace_tells_the_whole_run(folder: Path, package: dict[str, Any]) -> list[str]:
    path = folder / "trace.ndjson"
    events = (
        [json.loads(line) for line in path.read_text().splitlines() if line.strip()] if path.exists() else []
    )
    flagged = {
        r["evidence_id"]
        for r in package["evidence"]["records"]
        if any(f.get("kind") == "possible_injection" for f in r["flags"])
    }
    named = {i for e in events if e["type"] == "suspicious_text" for i in e["evidence_ids"]}
    opened = {e["hypothesis_id"] for e in events if e["type"] == "hypothesis_opened"}
    held = {h["hypothesis_id"] for h in package["investigation"]["hypotheses"]}
    ends = [e for e in events if e["type"] == "conclusion"]
    problems = [f"suspicious text in {i} is missing from the trace" for i in sorted(flagged - named)]
    problems += [f"{h} was never opened in the trace" for h in sorted(held - opened)]
    if len(ends) != 1:
        return [*problems, f"{len(ends)} conclusions in the trace"]
    if ends[0]["detail"]["root_cause"] != package["diagnosis"]["root_cause_statement"]:
        problems.append("the trace concludes something else than the package")
    return problems


CHECKS: dict[str, Check] = {
    "schema, links and formats": schema_links_and_formats,
    "JSON and HTML agree": views_agree,
    "claims supported by citations": citations_mean_something,
    "semantics re-derived from records": semantics_rederived,
    "decision state": decision_state,
    "proposal complete": proposal_is_complete,
    "privacy": privacy,
    "uncertainty stated": gaps_are_stated,
    "severity justified": severity_is_justified,
    "trace complete": trace_tells_the_whole_run,
    "timing": timing,
    "model contribution declared": model_contribution,
}


def specificity(packages: list[dict[str, Any]]) -> dict[str, Any]:
    real = [p for p in packages if p["observation"]["verdict"] == "REAL"]
    specific = [p for p in real if p["diagnosis"].get("leading_mechanism")]
    high = [p for p in real if p["diagnosis"]["cause_grade"] == "High"]
    return {
        "real_incidents": len(real),
        "with_a_specific_mechanism": len(specific),
        "graded_high": len(high),
        "blanket_abstention": bool(real) and len(specific) < len(real) / 2,
    }


def shortest(path: Path) -> str:
    return str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path)


def validate(roots: list[Path]) -> dict[str, Any]:
    started = time.monotonic()
    folders = sorted({p.parent for root in roots for p in root.rglob("package.json")})
    categories: dict[str, dict[str, Any]] = {
        name: {"passed": 0, "total": 0, "failures": []} for name in CHECKS
    }
    packages = []
    for folder in folders:
        package = json.loads((folder / "package.json").read_text())
        packages.append(package)
        for name, check in CHECKS.items():
            problems = check(folder, package)
            entry = categories[name]
            entry["total"] += 1
            if problems:
                entry["failures"].append({"path": shortest(folder), "problems": problems[:5]})
            else:
                entry["passed"] += 1
    fresh = ROOT / "runs/claimcheck/fresh/results.json"
    controls = None
    if fresh.exists():
        cases = json.loads(fresh.read_text())["cases"]
        confirmed = {k: v for k, v in cases.items() if v.get("kind") == "confirmed"}
        controls = {
            "source": str(fresh.relative_to(ROOT)),
            "confirmed_cases": len(confirmed),
            "confirmed_without_the_expected_mechanism": sorted(
                k for k, v in confirmed.items() if not v.get("fields", {}).get("mechanism", True)
            ),
            "confirmed_with_advice_withheld": sorted(k for k, v in confirmed.items() if v["abstained"]),
        }
    return {
        "folders": len(folders),
        "roots": [str(r) for r in roots],
        "elapsed_s": round(time.monotonic() - started, 1),
        "categories": categories,
        "specificity": specificity(packages),
        "positive_controls": controls,
    }


def markdown(report: dict[str, Any]) -> str:
    lines = [
        "# Validation report",
        "",
        f"{report['folders']} exported incidents under {', '.join(report['roots'])}; {report['elapsed_s']} s.",
        "",
        "| Category | Passed | Total |",
        "|---|---:|---:|",
        *[f"| {k} | {v['passed']} | {v['total']} |" for k, v in report["categories"].items()],
        "",
        f"Specificity: {json.dumps(report['specificity'])}",
        f"Positive controls: {json.dumps(report['positive_controls'])}",
        "",
    ]
    for name, entry in report["categories"].items():
        for failure in entry["failures"][:10]:
            lines.append(f"- {name}: {failure['path']}: {'; '.join(failure['problems'])}")
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Validate exported incident folders, reporting failures by category"
    )
    parser.add_argument("roots", type=Path, nargs="*", default=[ROOT / "runs/submission"])
    parser.add_argument("--output", type=Path, default=ROOT / "runs/validate")
    args = parser.parse_args()
    report = validate([r.resolve() for r in args.roots])
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "report.json").write_text(json.dumps(report, indent=1))
    (args.output / "report.md").write_text(markdown(report))
    print(markdown(report))
    failed = (
        any(v["failures"] for v in report["categories"].values())
        or report["specificity"]["blanket_abstention"]
    )
    sys.exit(1 if failed or not report["folders"] else 0)


if __name__ == "__main__":
    main()
