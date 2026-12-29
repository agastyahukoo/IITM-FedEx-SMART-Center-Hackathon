import argparse
import asyncio
import hashlib
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

from sqlalchemy import text

from eval.inprocess import ROOT, CaseRun, Engines, Runner, own_database, settings_for
from eval.model_mode import model_for
from eval.paired.cases import generate as generate_held_out
from tracer.exports.render import render_markdown
from tracer.exports.trace import usage_of

TARGET = ROOT / "desktop/cases"
VERIFIED = ROOT / "docs/examples/renamed_field"
FREIGHT = "amount paid to the merchant, after platform fees and including freight"
RECORDED = (
    ("verified-rename", "Verified rename", VERIFIED),
    ("freight-conflict", "Freight conflict", VERIFIED),
    ("unresolved-access", "Unresolved access", ROOT / "eval/cases/au_missing"),
    ("hidden-instruction", "Instruction hidden in a log", ROOT / "eval/cases/a5_injection"),
    ("self-healed", "Failure that cleared itself", ROOT / "eval/cases/a6_self_healed"),
    ("incomplete-input", "Incomplete input batch", ROOT / "eval/cases/dp_positive"),
    ("abnormal-input", "Abnormal input", ROOT / "eval/cases/dq_positive"),
    ("memory-limit", "Memory limit lowered", ROOT / "eval/cases/if_positive"),
)

CHOICES = ("model-choices", "Model choices", "h05")


def written(folder: Path, name: str, content: Any) -> str:
    held = content if isinstance(content, str) else json.dumps(content, indent=1, default=str) + "\n"
    (folder / name).write_text(held)
    return hashlib.sha256(held.encode()).hexdigest()


def keep(
    target: Path, ident: str, title: str, package: dict[str, Any], events: Any, usage: Any
) -> dict[str, Any]:
    folder = target / ident
    folder.mkdir(parents=True)
    run = package["run_declaration"]
    hashes = {
        "package.json": written(folder, "package.json", package),
        "events.json": written(folder, "events.json", events),
        "usage.json": written(folder, "usage.json", usage),
        "report.md": written(folder, "report.md", render_markdown(package)),
    }
    return {
        "id": ident,
        "title": title,
        "schema_version": package["schema_version"],
        "run_id": package["identity"]["run_id"],
        "status": package["recommendation"]["status"],
        "recorded_at": str(events[-1]["ts"]),
        "model": {
            "name": run["model_name"],
            "digest": run["model_digest"],
            "prompt_versions": run["prompt_versions"],
            "tokens": run["tokens"],
            "seconds": run["model_time_s"],
        }
        if run["model_name"] != "disabled"
        else None,
        "sha256": hashes,
    }


def redefine(path: Path) -> None:
    held = json.loads(path.read_text())
    held["contracts"][1]["fields"][0]["metric_definition"] = FREIGHT
    path.write_text(json.dumps(held, indent=1) + "\n")


def commit() -> str:
    done = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True)
    return done.stdout.strip()


def model_recording(target: Path) -> dict[str, Any]:
    source = ROOT / "docs/example-model"
    lines = [json.loads(line) for line in (source / "trace.ndjson").read_text().splitlines()]
    top = ("seq", "ts", "stage", "type")
    events = [
        {**{k: e[k] for k in top}, "payload": {k: v for k, v in e.items() if k not in top}} for e in lines
    ]
    package = json.loads((source / "package.json").read_text())
    usage = json.loads((source / "usage.json").read_text())
    return keep(target, "recorded-model", "Recorded model run", package, events, usage)


def recorded(target: Path, ident: str, title: str, run: CaseRun, engines: Engines) -> dict[str, Any]:
    run_id = run.package["identity"]["run_id"]
    with engines.migrator.connect() as connection:
        rows = connection.execute(
            text("select seq, ts, stage, type, payload from run_events where run_id = :r order by seq"),
            {"r": run_id},
        ).mappings()
        events = [dict(row) | {"ts": row["ts"].isoformat()} for row in rows]
        return keep(target, ident, title, run.package, events, usage_of(connection, run_id))


async def record_choices(target: Path, workdir: Path, database: str) -> None:
    ident, title, label = CHOICES
    client, _ = await model_for("local", allow_fallback=False)
    held = workdir / "held_out"
    shutil.rmtree(workdir, ignore_errors=True)
    generate_held_out(held)
    (held / "cases" / label).rename(held / "cases" / ident)
    index = json.loads((target / "index.json").read_text())
    shutil.rmtree(target / ident, ignore_errors=True)
    with own_database(database) as engines:
        run = await Runner(engines, settings_for(held / "cases", workdir / "runs"), client).run(ident)
        entry = recorded(target, ident, title, run, engines)
    index["cases"] = [e for e in index["cases"] if e["id"] != ident] + [entry | {"source_commit": commit()}]
    written(target, "index.json", index)


def kept_choices(target: Path) -> tuple[dict[str, str], list[dict[str, Any]]]:
    index = target / "index.json"
    entries = json.loads(index.read_text())["cases"] if index.exists() else []
    folder = target / CHOICES[0]
    files = {p.name: p.read_text() for p in folder.iterdir()} if folder.exists() else {}
    return files, [e for e in entries if e["id"] == CHOICES[0]]


async def record(target: Path, workdir: Path, database: str) -> None:
    files, choices = kept_choices(target)
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True)
    entries = []
    bundles = workdir / "bundles"
    shutil.rmtree(workdir, ignore_errors=True)
    for ident, _, source in RECORDED:
        shutil.copytree(source, bundles / ident)
    redefine(bundles / "freight-conflict/contracts.json")
    with own_database(database) as engines:
        runner = Runner(engines, settings_for(bundles, workdir / "runs"))
        for ident, title, _ in RECORDED:
            entries.append(recorded(target, ident, title, await runner.run(ident), engines))
    entries.append(model_recording(target))
    for name, content in files.items():
        (target / CHOICES[0]).mkdir(exist_ok=True)
        written(target / CHOICES[0], name, content)
    entries += choices
    index = {
        "schema": "tracer-replay/1",
        "synthetic": True,
        "source_commit": commit(),
        "cases": entries,
    }
    written(target, "index.json", index)


def main() -> None:
    parser = argparse.ArgumentParser(description="record the case library of the Windows viewer")
    parser.add_argument("--output", type=Path, default=TARGET)
    parser.add_argument("--workdir", type=Path, default=ROOT / "runs/replay-library")
    parser.add_argument("--database", default="tracer_replay")
    parser.add_argument("--model", action="store_true", help="record only the case that uses the model")
    args = parser.parse_args()
    work = record_choices if args.model else record
    asyncio.run(work(args.output, args.workdir, args.database))
    print(f"{args.output}: run npm run verify:cases --prefix desktop before you use it")


if __name__ == "__main__":
    main()
