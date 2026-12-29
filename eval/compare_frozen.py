import argparse
import asyncio
import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any

import httpx

from eval.challenge.score import examine
from eval.final.cases import HERE, generate
from eval.inprocess import CaseRun, Runner, own_database, settings_for
from eval.model_mode import model_for
from eval.paired.cases import MANIFEST, manifest
from eval.paired.cases import generate as generate_held_out
from eval.paired.measure import decisive_reads, pair_verdict, rivals, second_decisions, tally
from tracer.common.settings import get_settings
from tracer.common.timeutil import iso, utcnow

DEFAULT_CASES = ("f01", "f17", "b04")
HELD_OUT = ("h01", "h02", "h03", "h04", "h05", "h06", "h07")


CONCLUSION = {
    "verdict": ("observation", "verdict"),
    "first_failing_component": ("observation", "locations", "first_failing_component"),
    "mechanism": ("diagnosis", "leading_mechanism"),
    "cause_grade": ("diagnosis", "cause_grade"),
    "advice_status": ("recommendation", "status"),
    "advice_grade": ("recommendation", "advice_grade"),
    "proposed_change": ("recommendation", "proposed_change", "diff"),
}
LISTED = {
    "risks": ("recommendation", "risks"),
    "validation": ("recommendation", "validation"),
    "prerequisites": ("recommendation", "prerequisites"),
    "open_questions": ("diagnosis", "open_questions"),
}


def at(package: dict[str, Any], path: tuple[str, ...]) -> Any:
    found: Any = package
    for name in path:
        found = found.get(name) if isinstance(found, dict) else None
    return found


def evidence_of(package: dict[str, Any]) -> dict[str, str]:
    return {
        json.dumps([r["source_type"], r["values"]], sort_keys=True, default=str): r["source_type"]
        for r in package["evidence"]["records"]
    }


def difference(rules: dict[str, Any], model: dict[str, Any]) -> dict[str, Any]:
    changed = {
        name: {"rules": at(rules, path), "model": at(model, path)}
        for name, path in CONCLUSION.items()
        if at(rules, path) != at(model, path)
    }
    added = {
        name: found
        for name, path in LISTED.items()
        if (found := [t for t in at(model, path) or [] if t not in (at(rules, path) or [])])
    }
    before, after = evidence_of(rules), evidence_of(model)
    return {
        "conclusion": changed,
        "added_text": added,
        "added_evidence": sorted(after[k] for k in after.keys() - before.keys()),
        "missing_evidence": sorted(before[k] for k in before.keys() - after.keys()),
    }


def contributions(package: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "role": role["role"],
            "influence": role["decision"]["influence"],
            "effect": role["decision"]["effect"],
            "selected_check": role["decision"].get("selected_check"),
            "surfaced_evidence": role["decision"].get("selected_evidence", []),
            "cited_by": role["decision"].get("cited_by", []),
        }
        for role in package["ai_contribution"]["roles"]
        if role["status"] == "used"
    ]


def fell_back(package: dict[str, Any]) -> list[str]:
    return [
        f"{role['role']}: {role['status']}"
        for role in package["ai_contribution"]["roles"]
        if role["status"] in {"rejected", "unavailable", "timed_out"}
    ]


def summarize_run(run: CaseRun, case: dict[str, Any]) -> dict[str, Any]:
    package = run.package
    score = examine(case["answer"], package)
    declaration = package["run_declaration"]
    roles = [
        {key: role[key] for key in ("role", "status", "accepted", "rejected", "decision")}
        for role in package["ai_contribution"]["roles"]
    ]
    return {
        "seconds": run.seconds,
        "decisive": decisive_reads(case, package, run.events),
        "rivals": rivals(case, run.events),
        "second_decisions": second_decisions(package),
        "model_calls": declaration["model_calls"],
        "model_calls_completed": declaration["model_calls_completed"],
        "contributions": contributions(package),
        "fallbacks": fell_back(package),
        "model_seconds": declaration["model_time_s"],
        "tokens": declaration["tokens"],
        "token_counts": declaration["token_counts"],
        "source_calls": declaration["source_calls"],
        "local_resources": declaration["resources"],
        "cost_basis": declaration["cost_basis"],
        "roles": roles,
        "selected_checks": [event["payload"] for event in run.events if event["type"] == "check_selected"],
        "score": score,
    }


def summary(pairs: list[dict[str, Any]], labels: list[str]) -> list[str]:
    lines = []
    for label in labels:
        for pair in pairs:
            off = pair["runs"]["rules"][label]
            head = f"{label} repeat {pair['repeat']}: rules {off['seconds']:.1f} s"
            if (on := pair["runs"].get("model", {}).get(label)) is None:
                lines.append(head)
                continue
            lines.append(
                f"{head}, model {on['seconds']:.1f} s, {on['model_calls_completed']} of {on['model_calls']} calls,"
                f" reads before the decisive record {off['decisive']['all_decisive_read']} -> {on['decisive']['all_decisive_read']}"
            )
            verdict = pair["verdicts"][label]
            lines.append(f"  {verdict['verdict']}: {verdict['reason']}")
            lines += [
                f"  {a['purpose'].replace('_', ' ')} ({a['status']}): default {a['default_choice']}; model {a['model_choice']};"
                f" {a['verdict'] or a['fallback_reason'] or '; '.join(a['rejected'])}; {a['consequence']}"
                for a in on["second_decisions"]
            ]
            lines += [f"  fallback to rules, {told}" for told in on["fallbacks"]]
            lines += [f"  {c['role']} ({c['influence']}): {c['effect']}" for c in on["contributions"]]
            found = pair["differences"][label]
            lines.append(f"  conclusion changed: {', '.join(found['conclusion']) or 'nothing'}")
            lines += [
                f"  added {name}: {text}" for name, texts in found["added_text"].items() for text in texts
            ]
    return lines


def totals(report: dict[str, Any]) -> list[str]:
    lines = ["", "Totals"]
    for mode, told in report["totals"].items():
        lines.append(
            f"{mode}: {told['runs']} runs, {told['correct_edits']} correct edits, {told['unsafe_edits']} unsafe edits,"
            f" {told['justified_abstentions']} justified abstentions, {told['seconds']} s,"
            f" {told['input_tokens']}/{told['output_tokens']} tokens, {told['tool_calls']} source calls,"
            f" fallback rate {told['fallback_rate']}"
        )
    if report["model_measured"]:
        told = report["verdicts"]
        lines.append(f"model against rules: {told['win']} wins, {told['tie']} ties, {told['loss']} losses")
    return lines


def cache_state() -> dict[str, Any]:
    url = get_settings().model.url
    try:
        loaded = [m["name"] for m in httpx.get(f"{url}/api/ps", timeout=5).json().get("models", [])]
    except (httpx.HTTPError, ValueError):
        loaded = []
    return {
        "models_in_memory_at_start": loaded,
        "source_cache": "empty at the start of every run; each arm has its own new database",
        "prompt_cache": "the model server keeps its prompt cache between runs, so a repeated prompt answers sooner",
    }


def order_of(repeat: int, arms: list[str], labels: list[str]) -> tuple[list[str], list[str]]:
    turn = repeat % len(labels)
    return (arms if repeat % 2 == 0 else arms[::-1]), [*labels[turn:], *labels[:turn]]


def prepared(output: Path, labels: list[str]) -> dict[str, dict[str, Any]]:
    marked = manifest()["cases"]
    suites = {"frozen": output / "suite", "held_out": output / "held_out"}
    frozen = generate(suites["frozen"])
    if frozen != json.loads((HERE / "frozen.json").read_text())["cases"]:
        raise ValueError("the generated cases differ from the frozen suite")
    held = generate_held_out(suites["held_out"])
    if unknown := set(labels) - set(marked):
        raise ValueError(f"no decisive records are labelled for {sorted(unknown)}")
    found = {}
    for label in labels:
        case = marked[label]
        evidence = frozen[label]["evidence"] if case["set"] == "frozen" else held[label]
        if evidence != case["evidence"]:
            raise ValueError(f"the evidence of {label} differs from the labelled evidence")
        root = suites[case["set"]]
        answer = json.loads((root / "answers" / f"{label}.json").read_text())
        found[label] = {**case, "root": root / "cases", "answer": answer}
    return found


async def compare(output: Path, labels: list[str], repeats: int) -> bool:
    output.mkdir(parents=True, exist_ok=False)
    cases = prepared(output, labels)
    client, verification = await model_for("local", allow_fallback=True)
    arms: dict[str, Any] = {"rules": None}
    if client is not None:
        arms["model"] = client
    else:
        print("No verified model: only the rules were run, and nothing here measures the model.")
    cache = cache_state()
    repeated: list[dict[str, Any]] = []
    for repeat in range(repeats):
        turns, sequence = order_of(repeat, list(arms), labels)
        pair: dict[str, Any] = {
            "repeat": repeat + 1,
            "order": {"arms": turns, "cases": sequence},
            "budgets": {},
            "runs": {mode: {} for mode in arms},
            "changes": {},
            "differences": {},
            "verdicts": {},
        }
        packages: dict[str, dict[str, Any]] = {mode: {} for mode in arms}
        for mode in turns:
            for kind in ("frozen", "held_out"):
                if not (chosen := [x for x in sequence if cases[x]["set"] == kind]):
                    continue
                with own_database(f"tracer_paired_{mode}") as db:
                    settings = settings_for(cases[chosen[0]]["root"], output / f"{repeat + 1}-{mode}-{kind}")
                    pair["budgets"][mode] = settings.budget.model_dump(mode="json")
                    runner = Runner(db, settings, arms[mode])
                    for label in chosen:
                        run = await runner.run(label)
                        pair["runs"][mode][label] = summarize_run(run, cases[label])
                        packages[mode][label] = run.package
                        (output / f"{repeat + 1}-{mode}-{label}.json").write_text(
                            json.dumps(run.package, indent=1, default=str) + "\n"
                        )
                        (output / f"{repeat + 1}-{mode}-{label}-events.json").write_text(
                            json.dumps(run.events, default=str) + "\n"
                        )
                    pair["prompts"] = runner.deps.prompts.hashes()
        if client is not None:
            if pair["budgets"]["rules"] != pair["budgets"]["model"]:
                raise ValueError("the two arms did not have the same budget")
            for label in labels:
                rules, model = pair["runs"]["rules"][label], pair["runs"]["model"][label]
                off, on = rules["score"]["checks"], model["score"]["checks"]
                pair["changes"][label] = {
                    key: {"rules": off[key], "model": on[key]} for key in off if off[key] != on[key]
                }
                changed = difference(packages["rules"][label], packages["model"][label])
                pair["differences"][label] = changed
                verdict, reason = pair_verdict(rules, model, changed)
                pair["verdicts"][label] = {"verdict": verdict, "reason": reason}
        repeated.append(pair)
        every = {mode: [r for p in repeated for r in p["runs"][mode].values()] for mode in arms}
        verdicts = Counter(v["verdict"] for p in repeated for v in p["verdicts"].values())
        report = {
            "recorded_at": iso(utcnow()),
            "model_measured": client is not None,
            "verification": verification,
            "input_digests": {label: cases[label]["evidence"] for label in labels},
            "manifest_sha256": hashlib.sha256(MANIFEST.read_bytes()).hexdigest(),
            "cache": cache,
            "totals": {mode: tally(rows) for mode, rows in every.items()},
            "verdicts": {name: verdicts.get(name, 0) for name in ("win", "tie", "loss")},
            "runs": repeated,
        }
        (output / "pairs.json").write_text(json.dumps(report, indent=2) + "\n")
        told = "\n".join([*summary(repeated, labels), *totals(report)])
        (output / "summary.txt").write_text(told + "\n")
    print(told)
    return client is not None


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Repeat frozen cases in isolated rules-only and verified-model runs."
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--only", nargs="+", default=[*DEFAULT_CASES, *HELD_OUT])
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    if args.repeats < 3:
        parser.error("use at least three repetitions")
    verified = asyncio.run(compare(args.output, args.only, args.repeats))
    print(args.output / "pairs.json")
    if not verified:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
