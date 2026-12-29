import asyncio
import csv
import json
import random
import shutil
from collections import defaultdict
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from eval.inprocess import Runner, own_database, settings_for
from eval.model_mode import model_for
from eval.pilot.records import (
    Arm,
    Key,
    PilotError,
    Session,
    Study,
    Thresholds,
    Verdict,
    digest,
    load,
    read_rows,
    save,
    tree_digest,
    write_rows,
)
from eval.run_final import LIMIT_S, commit, machine
from tracer.exports.render import render_html

REVEALING = ("answer", "expected", "label", "solution", "truth", "verdict")
ARMS: tuple[Arm, Arm] = ("alone", "with_tracer")


def fresh(folder: Path) -> Path:
    if folder.exists() and any(folder.iterdir()):
        raise PilotError(f"{folder} already holds files; nothing was changed")
    folder.mkdir(parents=True, exist_ok=True)
    return folder.resolve()


def apart(study: Path, private: Path) -> None:
    study, private = study.resolve(), private.resolve()
    if study == private or study.is_relative_to(private) or private.is_relative_to(study):
        raise PilotError("keep the private folder with the answer key outside the study folder")


def checked_source(folder: Path) -> None:
    if not (folder / "manifest.json").is_file():
        raise PilotError(f"{folder.name} has no manifest.json")
    for path in folder.rglob("*"):
        if path.is_symlink():
            raise PilotError(f"{folder.name}: {path.name} is a link; copy the file instead")
        if any(word in path.name.lower() for word in REVEALING):
            raise PilotError(f"{folder.name}: the name {path.name} suggests an answer; remove or rename it")
        if path.is_file() and path.name != "manifest.json" and folder.name.encode() in path.read_bytes():
            raise PilotError(
                f"{folder.name}: {path.name} contains the name of the folder, which would undo the blinding;"
                " rename the folder"
            )


def schedule(
    cases: Mapping[str, tuple[str, str]], analysts: list[str], draw: random.Random
) -> dict[str, list[tuple[str, Arm]]]:
    strata: dict[tuple[str, str], list[str]] = defaultdict(list)
    for case, stratum in cases.items():
        strata[stratum].append(case)
    told: dict[str, list[tuple[str, Arm]]] = {name: [] for name in analysts}
    turn = draw.randrange(2)
    for stratum in sorted(strata):
        members = sorted(strata[stratum])
        draw.shuffle(members)
        for case in members:
            for number, analyst in enumerate(analysts):
                told[analyst].append((case, ARMS[(turn + number) % 2]))
            turn += 1
    for listed in told.values():
        draw.shuffle(listed)
    return told


def prepare(
    incidents: Path,
    key_file: Path,
    output: Path,
    private: Path,
    analysts: list[str],
    seed: int,
    thresholds: Path | None = None,
) -> Study:
    apart(output, private)
    if key_file.resolve().is_relative_to(incidents.resolve()):
        raise PilotError("keep the answer key outside the incidents folder")
    key = load(Key, key_file)
    found = {p.name for p in incidents.iterdir() if p.is_dir()}
    if odd := sorted(found ^ set(key.incidents)):
        raise PilotError(f"the key and the incidents folder differ: {', '.join(odd)}")
    if len(analysts) < 2 or len(set(analysts)) != len(analysts):
        raise PilotError("name at least two different analysts, so that each incident is seen both ways")
    if labelled := sorted({n for a in key.incidents.values() for n in a.labelled_by} & set(analysts)):
        raise PilotError(f"{', '.join(labelled)} labelled incidents and may not investigate them")
    for name in sorted(found):
        checked_source(incidents / name)
    agreed = load(Thresholds, thresholds) if thresholds else None
    output, private = fresh(output), fresh(private)
    draw = random.Random(seed)
    names = sorted(found)
    draw.shuffle(names)
    renamed = {name: f"case-{number:03d}" for number, name in enumerate(names, start=1)}
    for name, case in renamed.items():
        target = output / "cases" / case
        shutil.copytree(incidents / name, target)
        manifest = json.loads((target / "manifest.json").read_text())
        save(target / "manifest.json", {**manifest, "scenario_id": case})
    save(private / "cases.json", {case: name for name, case in renamed.items()})
    shutil.copyfile(key_file, private / "key.json")
    study = Study(
        created_at=datetime.now(UTC),
        origin=key.origin,
        seed=seed,
        key_digest=digest(private / "key.json"),
        cases={case: tree_digest(output / "cases" / case) for case in sorted(renamed.values())},
        analysts=analysts,
        thresholds=agreed,
    )
    save(output / "study.json", study.model_dump(mode="json"))
    strata = {renamed[n]: (a.kind, a.difficulty) for n, a in key.incidents.items()}
    for analyst, listed in schedule(strata, analysts, draw).items():
        folder = output / "analysts" / analyst
        folder.mkdir(parents=True)
        rows = [{"case": case, "analyst": analyst, "arm": arm} for case, arm in listed]
        write_rows(Session, folder / "sessions.csv", rows)
    return study


def opened(folder: Path) -> Study:
    study = load(Study, folder / "study.json")
    changed = [c for c, wanted in study.cases.items() if tree_digest(folder / "cases" / c) != wanted]
    if changed or {p.name for p in (folder / "cases").iterdir()} != set(study.cases):
        raise PilotError(f"the cases changed after the study was prepared: {', '.join(changed)}")
    return study


def guarded(folder: Path, study: Study) -> None:
    for path in folder.rglob("*"):
        if path.is_file() and (path.name == "key.json" or digest(path) == study.key_digest):
            raise PilotError(f"{path} is the answer key; Tracer must not run where it can be read")


async def investigate(runner: Runner, cases: list[str], keep: Path) -> dict[str, dict[str, Any]]:
    told: dict[str, dict[str, Any]] = {}
    for case in cases:
        try:
            run = await asyncio.wait_for(runner.run(case), LIMIT_S)
        except Exception as error:
            told[case] = {"failed": type(error).__name__}
            continue
        save(keep / f"{case}.json", run.package)
        (keep / f"{case}.html").write_text(render_html(run.package))
        declared = run.package["run_declaration"]
        told[case] = {
            "seconds": round(run.seconds, 2),
            "source_calls": sum(declared["source_calls"].values()),
            "model_calls": declared["model_calls"],
            "tokens": sum(declared["tokens"].values()),
        }
    return told


def replay(folder: Path, with_model: bool) -> dict[str, Any]:
    study = opened(folder)
    guarded(folder, study)
    keep = fresh(folder / "tracer")
    client, checked = asyncio.run(model_for("local" if with_model else "rules"))
    with own_database("tracer_pilot") as engines:
        runner = Runner(engines, settings_for((folder / "cases").resolve(), keep / "work"), client)
        told = asyncio.run(investigate(runner, sorted(study.cases), keep))
    opened(folder)
    summary = {
        "commit": commit(),
        "model": checked,
        "machine": machine(),
        "sources_unchanged": True,
        "cases": told,
    }
    save(keep / "replay.json", summary)
    for analyst in study.analysts:
        reports = folder / "analysts" / analyst / "reports"
        reports.mkdir()
        for session in planned(folder, analyst):
            report = keep / f"{session['case']}.html"
            if session["arm"] == "with_tracer" and report.exists():
                shutil.copyfile(report, reports / report.name)
    return summary


def planned(folder: Path, analyst: str) -> list[dict[str, str]]:
    with (folder / "analysts" / analyst / "sessions.csv").open(newline="", encoding="utf-8-sig") as file:
        return [{k: row[k] for k in ("case", "analyst", "arm")} for row in csv.DictReader(file)]


def sessions_of(folder: Path, study: Study) -> tuple[list[Session], int]:
    held: list[Session] = []
    waiting = 0
    for analyst in study.analysts:
        rows, blank = read_rows(
            Session, folder / "analysts" / analyst / "sessions.csv", {"case", "analyst", "arm"}
        )
        held += rows
        waiting += blank
        if any(r.analyst != analyst or r.case not in study.cases for r in rows):
            raise PilotError(f"the sessions of {analyst} name another analyst or an unknown case")
    pairs = [(s.case, s.analyst) for s in held]
    if len(set(pairs)) != len(pairs):
        raise PilotError("an analyst recorded the same case twice")
    return held, waiting


def advice_of(package: dict[str, Any]) -> str:
    said = package["recommendation"]
    change = said.get("proposed_change") or {}
    return " ".join(str(v) for v in (said.get("action"), change.get("diff")) if v)


def adjudicate(folder: Path, private: Path, adjudicators: list[str]) -> int:
    apart(folder, private)
    study = opened(folder)
    if len(set(adjudicators)) < 2:
        raise PilotError("name at least two different adjudicators")
    if taken := sorted(set(adjudicators) & {*study.analysts, *load(Key, private / "key.json").tuned_by}):
        raise PilotError(f"{', '.join(taken)} investigated or tuned Tracer and may not adjudicate")
    if (private / "blind.json").exists():
        raise PilotError("the answers were already blinded; nothing was changed")
    sessions, _ = sessions_of(folder, study)
    answers = [
        {
            "case": s.case,
            "arm": s.arm,
            "analyst": s.analyst,
            "confidence": s.confidence,
            "conclusion": s.conclusion,
            "advice": s.advice,
            "escalated": s.escalated,
        }
        for s in sessions
    ]
    for case in sorted(study.cases):
        if (path := folder / "tracer" / f"{case}.json").exists():
            package = json.loads(path.read_text())
            answers.append(
                {
                    "case": case,
                    "arm": "tracer",
                    "analyst": "",
                    "confidence": package["diagnosis"]["cause_grade"],
                    "conclusion": package["diagnosis"]["root_cause_statement"],
                    "advice": advice_of(package),
                    "escalated": str(package["observation"]["verdict"]).upper() == "REAL",
                }
            )
    random.Random(f"{study.seed}:{study.key_digest}").shuffle(answers)
    blind = {f"answer-{number:03d}": told for number, told in enumerate(answers, start=1)}
    key = load(Key, private / "key.json")
    names = json.loads((private / "cases.json").read_text())
    save(private / "blind.json", blind)
    sheet = [
        {"answer": ident, **{k: told[k] for k in ("case", "conclusion", "advice", "confidence")}}
        | {"key": key.incidents[names[told["case"]]].conclusion}
        for ident, told in sorted(blind.items(), key=lambda kv: (kv[1]["case"], kv[0]))
    ]
    for name in [*dict.fromkeys(adjudicators)]:
        target = private / "adjudicators" / name
        target.mkdir(parents=True)
        save(target / "answers.json", sheet)
        write_rows(
            Verdict,
            target / "verdicts.csv",
            [{"answer": row["answer"], "adjudicator": name} for row in sheet],
        )
    return len(sheet)
