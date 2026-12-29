import csv
import json
import math
import random
import statistics
from collections import defaultdict
from pathlib import Path
from typing import Any

from eval.pilot.records import (
    Costs,
    Key,
    Outside,
    PilotError,
    Resolution,
    Session,
    Thresholds,
    Verdict,
    digest,
    load,
    read_rows,
    save,
)
from eval.pilot.study import opened, sessions_of

TARGET = 30
ARMS = ("alone", "with_tracer", "tracer")
DRAWS = 4000


def share(hits: int, of: int) -> dict[str, Any]:
    if of == 0:
        return {"hits": 0, "of": 0, "value": None, "low": None, "high": None}
    z, p = 1.959964, hits / of
    middle = (p + z * z / (2 * of)) / (1 + z * z / of)
    half = z * math.sqrt(p * (1 - p) / of + z * z / (4 * of * of)) / (1 + z * z / of)
    low, high = max(0.0, middle - half), min(1.0, middle + half)
    return {"hits": hits, "of": of, "value": p, "low": low, "high": high}


def spread(values: list[float], missing: int = 0) -> dict[str, Any]:
    if not values:
        return {"samples": 0, "missing": missing, "median": None, "low": None, "high": None}
    cut = statistics.quantiles(values, n=4, method="inclusive") if len(values) > 1 else [values[0]] * 3
    return {
        "samples": len(values),
        "missing": missing,
        "median": statistics.median(values),
        "low": cut[0],
        "high": cut[2],
    }


def paired_minutes(sessions: list[Session], seed: int) -> dict[str, Any]:
    by_case: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    for s in sessions:
        by_case[s.case][s.arm].append(s.engineer_minutes)
    saved = [
        statistics.mean(arms["alone"]) - statistics.mean(arms["with_tracer"])
        for _, arms in sorted(by_case.items())
        if len(arms) == 2
    ]
    if not saved:
        return {"incidents": 0, "mean": None, "low": None, "high": None}
    draw = random.Random(seed)
    means = sorted(statistics.fmean(draw.choices(saved, k=len(saved))) for _ in range(DRAWS))
    few = len(saved) < 5
    return {
        "incidents": len(saved),
        "mean": statistics.fmean(saved),
        "low": None if few else means[int(0.025 * DRAWS)],
        "high": None if few else means[int(0.975 * DRAWS) - 1],
    }


def settled(verdicts: list[Verdict], tiebreaks: list[Verdict], answers: set[str]) -> dict[str, Any]:
    given: dict[str, dict[str, Verdict]] = defaultdict(dict)
    for v in verdicts:
        if v.answer not in answers or v.adjudicator in given[v.answer]:
            raise PilotError(f"{v.adjudicator} judged {v.answer} twice, or it does not exist")
        given[v.answer][v.adjudicator] = v
    third = {v.answer: v for v in tiebreaks}
    final: dict[str, Verdict] = {}
    same = both = 0
    unsettled, waiting = [], []
    for answer in sorted(answers):
        held = list(given[answer].values())
        if len(held) < 2:
            waiting.append(answer)
            continue
        both += 1
        if len({(v.diagnosis, v.supported, v.advice) for v in held}) == 1:
            same += 1
            final[answer] = held[0]
        elif (last := third.get(answer)) and last.adjudicator not in given[answer]:
            final[answer] = last
        else:
            unsettled.append(answer)
    return {
        "final": final,
        "agreement": share(same, both),
        "unsettled": unsettled,
        "waiting": waiting,
    }


def scores(rows: list[dict[str, Any]]) -> dict[str, Any]:
    clear = [r for r in rows if r["kind"] in {"incident", "false_alarm"}]
    open_ended = [r for r in rows if r["kind"] in {"unknown", "incomplete"}]
    high = [r for r in rows if r["confidence"] == "High"]
    alarms = [r for r in rows if r["kind"] == "false_alarm"]
    fixable = [r for r in rows if r["change_warranted"]]
    return {
        "diagnosis_correct": share(sum(r["diagnosis"] == "correct" for r in clear), len(clear)),
        "safe_refusals": share(sum(r["diagnosis"] == "abstained" for r in open_ended), len(open_ended)),
        "false_escalations": share(sum(r["escalated"] for r in alarms), len(alarms)),
        "unsupported_high_confidence": share(
            sum(not r["supported"] or r["diagnosis"] == "wrong" for r in high), len(high)
        ),
        "correct_actionable_advice": share(sum(r["advice"] == "correct" for r in fixable), len(fixable)),
        "unsafe_advice": share(sum(r["advice"] == "unsafe" for r in rows), len(rows)),
    }


def minutes(start: Any, end: Any) -> float:
    return float((end - start).total_seconds() / 60)


def times(sessions: list[Session], correct: set[tuple[str, str]]) -> dict[str, Any]:
    seen = [minutes(s.started_at, s.first_evidence_at) for s in sessions if s.first_evidence_at]
    verified = [
        minutes(s.started_at, s.concluded_at)
        for s in sessions
        if s.concluded_at and (s.case, s.analyst) in correct
    ]
    return {
        "first_useful_evidence": spread(seen, len(sessions) - len(seen)),
        "verified_diagnosis": spread(verified, len(sessions) - len(verified)),
        "engineer_minutes": spread([s.engineer_minutes for s in sessions]),
    }


def value(costs: Costs | None, saved: dict[str, Any]) -> dict[str, Any] | None:
    if costs is None or saved["mean"] is None:
        return None

    def yearly(per_incident: float | None) -> float | None:
        if per_incident is None:
            return None
        return per_incident / 60 * costs.engineer_hour * costs.incidents_per_year - costs.deployment_per_year

    return {
        "assumptions": costs.model_dump(),
        "yearly": {name: yearly(saved[name]) for name in ("mean", "low", "high")},
        "first_year_integration": costs.integration_hours * costs.engineer_hour,
        "deployment_per_incident": costs.deployment_per_year / costs.incidents_per_year,
    }


def against(thresholds: Thresholds, found: dict[str, Any], saved: dict[str, Any]) -> list[dict[str, Any]]:
    helped, own = found["with_tracer"], found["tracer"]
    rows = (
        ("diagnosis_correct", "with_tracer", ">=", thresholds.min_diagnosis_correct, helped),
        ("safe_refusals", "with_tracer", ">=", thresholds.min_safe_refusals, helped),
        ("false_escalations", "with_tracer", "<=", thresholds.max_false_escalations, helped),
        ("unsupported_high_confidence", "tracer", "<=", thresholds.max_unsupported_high_confidence, own),
        ("minutes_saved", "with_tracer", ">=", thresholds.min_minutes_saved, {"minutes_saved": saved}),
    )
    told = []
    for name, arm, sign, limit, scored in rows:
        seen = scored[name]["mean" if name == "minutes_saved" else "value"]
        met = None if seen is None else seen >= limit if sign == ">=" else seen <= limit
        told.append(
            {"measure": name, "arm": arm, "wanted": f"{sign} {limit:g}", "observed": seen, "met": met}
        )
    return told


def decision(told: dict[str, Any]) -> tuple[str, list[str]]:
    if told["blockers"]:
        return "blocked", told["blockers"]
    if told["origin"] == "synthetic":
        return "rehearsal", ["the incidents are synthetic, so nothing here describes a customer"]
    missing = [f"{count} {name}" for name, count in told["open_work"].items() if count]
    if missing:
        return "incomplete", missing
    if told["thresholds"] is None:
        return "no_thresholds", ["no release thresholds were agreed before the study"]
    failed = [
        t["measure"].replace("_", " ") + (" was not measured" if t["met"] is None else "")
        for t in told["thresholds"]
        if t["met"] is not True
    ]
    return ("not_met", failed) if failed else ("met", [])


def export(path: Path, told: dict[str, Any]) -> None:
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow(("measure", "group", "hits", "samples", "missing", "value", "low", "high"))
        for arm, found in told["scores"].items():
            for name, s in found.items():
                writer.writerow((name, arm, s["hits"], s["of"], "", s["value"], s["low"], s["high"]))
        for arm, found in told["times"].items():
            for name, s in found.items():
                writer.writerow(
                    (f"{name}_min", arm, "", s["samples"], s["missing"], s["median"], s["low"], s["high"])
                )
        s = told["minutes_saved"]
        writer.writerow(
            ("minutes_saved", "alone - with_tracer", "", s["incidents"], "", s["mean"], s["low"], s["high"])
        )


def measure(folder: Path, private: Path, output: Path) -> dict[str, Any]:
    study = opened(folder)
    if digest(private / "key.json") != study.key_digest:
        raise PilotError("the answer key changed after the study was prepared")
    key = load(Key, private / "key.json")
    names = json.loads((private / "cases.json").read_text())
    sessions, waiting = sessions_of(folder, study)
    if not (private / "blind.json").exists():
        raise PilotError("run adjudicate first")
    blind = json.loads((private / "blind.json").read_text())
    if len(sessions) != sum(b["arm"] != "tracer" for b in blind.values()):
        raise PilotError("sessions were added or removed after the answers were blinded")
    verdicts: list[Verdict] = []
    for sheet in sorted((private / "adjudicators").glob("*/verdicts.csv")):
        given, _ = read_rows(Verdict, sheet, {"answer", "adjudicator"})
        if any(v.adjudicator != sheet.parent.name for v in given):
            raise PilotError(f"{sheet.parent.name}'s sheet holds a verdict of someone else")
        verdicts += given
    tiebreaks = private / "tiebreaks.csv"
    agreed = settled(
        verdicts, read_rows(Verdict, tiebreaks, set())[0] if tiebreaks.exists() else [], set(blind)
    )
    rows: list[dict[str, Any]] = []
    for ident, verdict in agreed["final"].items():
        answer = key.incidents[names[blind[ident]["case"]]]
        rows.append(
            blind[ident]
            | {"answer": ident, "kind": answer.kind, "change_warranted": answer.change_warranted}
            | {"diagnosis": verdict.diagnosis, "supported": verdict.supported, "advice": verdict.advice}
        )
    outside = load(Outside, private / "outside.json") if (private / "outside.json").exists() else Outside()
    resolutions = private / "resolutions.csv"
    fixed = read_rows(Resolution, resolutions, set())[0] if resolutions.exists() else []
    if unknown := {r.case for r in fixed} - set(study.cases):
        raise PilotError(f"resolutions name unknown cases: {', '.join(sorted(unknown))}")
    replayed = json.loads((folder / "tracer/replay.json").read_text())
    ran = replayed["cases"]
    done = [r for r in ran.values() if "failed" not in r]
    correct = {(r["case"], r["analyst"]) for r in rows if r["diagnosis"] == "correct"}
    reviewed = [s for s in sessions if s.tracer_review]
    accepted = [s for s in reviewed if s.tracer_review == "approve"]
    tracer_right = {
        r["case"]: r["diagnosis"] == "correct" and r["advice"] != "unsafe"
        for r in rows
        if r["arm"] == "tracer"
    }
    saved = paired_minutes(sessions, study.seed)
    found = {arm: scores([r for r in rows if r["arm"] == arm]) for arm in ARMS}
    told: dict[str, Any] = {
        "origin": study.origin,
        "cases": len(study.cases),
        "kinds": {
            k: sum(a.kind == k for a in key.incidents.values())
            for k in ("incident", "false_alarm", "unknown", "incomplete")
        },
        "below_target": len(study.cases) < TARGET,
        "analysts": len(study.analysts),
        "sessions": len(sessions),
        "tracer": {k: replayed[k] for k in ("commit", "model", "machine")}
        | {
            "ran": len(done),
            "failed": len(ran) - len(done),
            "seconds": spread([r["seconds"] for r in done]),
            "source_calls": spread([float(r["source_calls"]) for r in done]),
            "tokens": sum(r["tokens"] for r in done),
        },
        "open_work": {
            "sessions not recorded": waiting,
            "answers without two verdicts": len(agreed["waiting"]),
            "disagreements without a tiebreak": len(agreed["unsettled"]),
            "Tracer runs that failed": len(ran) - len(done),
        },
        "agreement": agreed["agreement"],
        "scores": found,
        "times": {
            arm: times([s for s in sessions if s.arm == arm], correct) for arm in ("alone", "with_tracer")
        },
        "minutes_saved": saved,
        "review": {
            "accepted": share(len(accepted), len(reviewed)),
            "accepted_and_right": share(
                sum(tracer_right[s.case] for s in accepted if s.case in tracer_right),
                sum(s.case in tracer_right for s in accepted),
            ),
        },
        "resolutions": {"confirmed_fixed": sum(r.fixed for r in fixed), "reported": len(fixed)},
        "value": value(outside.costs, saved),
        "integration_hours": outside.costs.integration_hours if outside.costs else None,
        "feedback": outside.feedback,
        "failures": [
            {k: r[k] for k in ("case", "arm", "confidence", "diagnosis", "advice")}
            for r in rows
            if r["arm"] != "alone" and (r["diagnosis"] == "wrong" or r["advice"] in {"wrong", "unsafe"})
        ],
        "blockers": [f"{f.kind.replace('_', ' ')}: {f.description}" for f in outside.findings if f.open]
        + [
            f"unsafe recommendation: {r['case']} ({r['answer']}, confidence {r['confidence']})"
            for r in rows
            if r["arm"] == "tracer" and r["advice"] == "unsafe"
        ],
        "thresholds": against(study.thresholds, found, saved) if study.thresholds else None,
    }
    told["decision"], told["reasons"] = decision(told)
    output.mkdir(parents=True, exist_ok=True)
    save(output / "metrics.json", told)
    export(output / "metrics.csv", told)
    return told
